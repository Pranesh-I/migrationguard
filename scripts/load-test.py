"""Opt-in fixture benchmark. Run with pytest from backend, never against production."""
# ruff: noqa: F811

import json
import math
import os
import platform
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
import uvicorn
from app.core.security import SESSION_COOKIE
from app.core.settings import Settings
from app.db.models import AnalysisJob, AnalysisReport, GitHubCheckOutbox, OutboxEvent
from app.db.session import Database
from app.integrations.github import checks
from app.jobs.dispatcher import DispatchCounts, dispatch_once
from app.jobs.leases import MAX_JOB_ATTEMPTS, RETRY_DELAYS
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from tests import browser_server
from tests.integration import browser
from tests.integration.test_github_reconciliation import drain, runs, scheduling, send  # noqa: F401
from tests.integration.test_inventory_models import add, db, inventory  # noqa: F401
from tests.integration.test_job_models import _job, queued_job  # noqa: F401
from tests.integration.test_jobs import (
    _job_at,
    _redis_relay,
    _worker,
    broker,  # noqa: F401
    database,  # noqa: F401
    job_id,  # noqa: F401
)

pytest_plugins = ["tests.conftest", "tests.integration.conftest"]
pytestmark = pytest.mark.integration


def record(name, values):
    path = Path(os.environ["LOAD_TEST_RESULTS"])
    result = json.loads(path.read_text()) if path.exists() else {
        "measured_at": datetime.now(UTC).isoformat(),
        "environment": {
            "os": platform.platform(), "python": platform.python_version(),
            **{package: version(package) for package in ("celery", "redis", "sqlalchemy")},
            "scope": "disposable local staging fixture, one prefork worker, no live GitHub",
        },
    }
    result[name] = values
    path.write_text(json.dumps(result, indent=2) + "\n")


def wait(check, timeout=120):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if value := check():
            return value
        sleep(0.1)
    pytest.fail("Operational fixture did not reach its target state")


def test_api_staging_p95(platform_database, monkeypatch):
    # Bind first to reserve a collision-free real TCP listener.
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setattr(browser, "ORIGIN", origin)
        settings = Settings(
            database_url=platform_database.runtime.render_as_string(hide_password=False),
            celery_broker_url=os.environ["TEST_REDIS_URL"], app_origin=origin,
            auth_rate_limit=1000,
        )
        app = create_app(settings)
        with TestClient(app, base_url=origin) as client, closing(
            Database(platform_database.runtime)
        ) as store, closing(Database(platform_database.migration)) as owner:
            fixtures = browser_server.seed(client, store, owner)
            client.cookies.clear()
            response = browser.post(client, "login", json={
                "email": fixtures["admin"], "password": browser.PASSWORD,
            })
            assert response.status_code == 200
            token = client.cookies[SESSION_COOKIE]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            wait(lambda: server.started, 20)
            paths = ["/api/v1/auth/me", f"/api/v1/jobs/{fixtures['failed']}",
                     f"/api/v1/reports/{fixtures['golden']}",
                     f"/api/v1/reports/{fixtures['additive']}"]
            with httpx.Client(base_url=origin, cookies={SESSION_COOKIE: token}, timeout=10) as http:
                for path in paths:
                    assert http.get(path).status_code == 200

                def request(index):
                    start = monotonic()
                    response = http.get(paths[index % len(paths)])
                    elapsed = (monotonic() - start) * 1000
                    assert response.status_code == 200
                    assert response.json()
                    return elapsed

                start = monotonic()
                with ThreadPoolExecutor(4) as pool:
                    samples = list(pool.map(request, range(200)))
                seconds = monotonic() - start
            p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
            record("api", {"samples": 200, "concurrency": 4, "warmups": 4,
                           "p95_ms": p95, "max_ms": max(samples), "elapsed_s": seconds,
                           "errors": 0, "target_p95_ms": 500, "samples_ms": samples})
            assert p95 <= 500
        finally:
            server.should_exit = True
            thread.join(timeout=15)
            assert not thread.is_alive()


def test_backlog_age(database, platform_database, tmp_path, db, queued_job, broker):
    url, prefix, _ = broker
    first, frozen = queued_job
    jobs = [first.id]
    for _ in range(31):
        job = _job(frozen, first.requested_by, input_key=uuid4().hex * 2)
        add(db, job)
        add(db, OutboxEvent(job_id=job.id, kind="ANALYSIS_QUEUED"))
        jobs.append(job.id)
    db.commit()
    with _worker(platform_database, tmp_path, "backlog", url, prefix):
        with database.session() as session:
            initial_age = session.scalar(select(
                func.extract("epoch", func.clock_timestamp() - func.min(AnalysisJob.created_at))
            ).where(AnalysisJob.id.in_(jobs)))
        start = monotonic()
        assert dispatch_once(database) == DispatchCounts(sent=32)

        def complete():
            with database.session() as session:
                return session.scalar(select(func.count()).select_from(AnalysisJob).where(
                    AnalysisJob.id.in_(jobs), AnalysisJob.state == "COMPLETED",
                )) == 32

        wait(complete)
        drain_s = monotonic() - start
        with database.session() as session:
            ages = list(session.scalars(select(func.extract(
                "epoch", AnalysisJob.finished_at - AnalysisJob.created_at,
            )).where(AnalysisJob.id.in_(jobs))))
            assert session.scalar(select(func.count()).select_from(AnalysisReport).where(
                AnalysisReport.job_id.in_(jobs),
            )) == 32
        record("backlog", {"samples": 32, "initial_oldest_age_s": float(initial_age),
                           "drain_s": drain_s, "max_created_to_finished_s": float(max(ages)),
                           "target_max_age_s": 60, "remaining": 0})
        assert max(ages) <= 60


def test_real_celery_retry_timing(database, platform_database, tmp_path, job_id, broker):
    url, prefix, _ = broker
    with _worker(platform_database, tmp_path, "real-delay", url, prefix,
                 TEST_JOBS_RETRY="1"):
        start = monotonic()
        attempts = []
        delays = []
        for attempt in range(1, MAX_JOB_ATTEMPTS + 1):
            wait(lambda: dispatch_once(database).sent == 1)
            state = "FAILED" if attempt == MAX_JOB_ATTEMPTS else "QUEUED"
            wait(lambda: _job_at(database, job_id, state, attempt))
            attempts.append(monotonic() - start)
            if state == "QUEUED":
                with database.session() as session:
                    event = session.scalar(select(OutboxEvent).where(
                        OutboxEvent.job_id == job_id, OutboxEvent.sequence == attempt,
                    ))
                    delays.append((event.available_at - event.created_at).total_seconds())
        record("celery_retries", {"samples": 1, "attempts": 4, "attempt_elapsed_s": attempts,
                                  "stored_delay_s": delays, "clock_advanced": False,
                                  "elapsed_s": attempts[-1], "target_max_s": 90})
        assert all(delay >= expected for delay, expected in zip(delays, RETRY_DELAYS, strict=True))
        assert 65 <= attempts[-1] <= 90


def test_redis_recovery(database, platform_database, tmp_path, job_id, broker, monkeypatch):
    url, prefix, _ = broker
    with _redis_relay(url) as (endpoint, online):
        monkeypatch.setenv("CELERY_BROKER_URL", endpoint)
        assert dispatch_once(database) == DispatchCounts(broker_failures=1)
        assert _job_at(database, job_id, "QUEUED", 0)
        online.set()
        restored = monotonic()
        # Preserve the real five-second SQL outbox retry eligibility.
        with _worker(platform_database, tmp_path, "redis-recovery", endpoint, prefix):
            wait(lambda: dispatch_once(database).sent == 1)
            wait(lambda: _job_at(database, job_id, "COMPLETED", 1))
        elapsed = monotonic() - restored
        record("redis_recovery", {"samples": 1, "restored_to_completed_s": elapsed,
                                  "target_max_s": 30, "clock_advanced": False,
                                  "fault": "isolated TCP relay unavailable during publish"})
        assert elapsed <= 30


def test_github_publish_lag(scheduling, monkeypatch):
    database, settings, github, remote, env_id = scheduling
    # No-SQL is a valid terminal PR outcome. This measures the publication outbox,
    # independently of analysis duration. GitHub itself is a deterministic fake.
    remote.head = "f" * 40
    send(database, remote)
    drain(database, settings, github)
    run, = runs(database, env_id)
    original = remote.publish_check

    def unavailable(*_args):
        from app.core.errors import ApiError
        raise ApiError(503, "github_unavailable", "GitHub is unavailable")

    start = monotonic()
    monkeypatch.setattr(remote, "publish_check", unavailable)
    assert checks.publish_once(database, settings, github)
    with database.session() as session:
        retry_at = session.get(GitHubCheckOutbox, run.id).retry_after
        assert retry_at > datetime.now(UTC)
    monkeypatch.setattr(remote, "publish_check", original)
    wait(lambda: checks.publish_once(database, settings, github))
    elapsed = monotonic() - start
    assert remote.publications == [(run.id, remote.head)]
    with database.session() as session:
        assert session.get(GitHubCheckOutbox, run.id).processed_at is not None
    record("github_publication", {"samples": 1, "outage_to_receipt_s": elapsed,
                                  "target_max_s": 45, "clock_advanced": False,
                                  "remote": "in-process fixture returning one 503 then success"})
    assert 30 <= elapsed <= 45
