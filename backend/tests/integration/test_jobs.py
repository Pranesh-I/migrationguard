"""Exercise recovery using real Celery workers, PostgreSQL, and Redis."""

import os
import select as io_select
import signal
import socket
import socketserver
import subprocess
import sys
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from redis import Redis
from sqlalchemy import func, select

from app.db.models import AnalysisFinding, AnalysisJob, AnalysisReport, OutboxEvent
from app.db.session import Database
from app.jobs import report
from app.jobs.celery_app import ANALYSIS_QUEUE, ANALYSIS_TASK, celery_app
from app.jobs.dispatcher import DispatchCounts, dispatch_once
from app.jobs.leases import MAX_JOB_ATTEMPTS, RETRY_DELAYS, Lease, Phase
from app.jobs.reconciler import QUEUED_STALE_AFTER, ReconcileCounts, reconcile_once
from tests.conftest import disposable_platform_database
from tests.integration.test_inventory_models import db as db
from tests.integration.test_inventory_models import inventory as inventory
from tests.integration.test_job_models import queued_job as queued_job

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.name != "posix", reason="Celery prefork requires a POSIX test host"),
]


@pytest.fixture
def platform_database():
    with disposable_platform_database() as platform:
        yield platform


@pytest.fixture
def database(platform_database):
    store = Database(platform_database.runtime)
    try:
        yield store
    finally:
        store.close()


@pytest.fixture
def job_id(db, queued_job):
    job, _ = queued_job
    result = job.id
    db.commit()
    return result


@pytest.fixture
def broker(monkeypatch):
    assert (url := os.getenv("TEST_REDIS_URL")), "TEST_REDIS_URL is required"
    prefix = f"migrationguard:test:{uuid4().hex}:"
    monkeypatch.setenv("CELERY_BROKER_URL", url)
    monkeypatch.setitem(celery_app.conf, "broker_transport_options",
                        celery_app.conf.broker_transport_options | {"global_keyprefix": prefix})
    with Redis.from_url(url, socket_timeout=3) as redis:
        try:
            yield url, prefix, redis
        finally:
            for key in redis.scan_iter(match=prefix + "*"):
                redis.delete(key)


def _wait_for(check, description, *, log=None, worker=None):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        if value := check():
            return value
        if worker is not None and worker.poll() is not None:
            break
        sleep(0.05)
    logs = log.read_text(encoding="utf-8", errors="replace") if log else ""
    pytest.fail(f"Timed out waiting for {description}\n{logs[-6000:]}")


@contextmanager
def _worker(platform_database, tmp_path, label, broker_url, prefix, **faults):
    log = tmp_path / f"{label}.log"
    env = os.environ | {
        "CELERY_BROKER_URL": broker_url,
        "DATABASE_URL": platform_database.runtime.render_as_string(hide_password=False),
        "TEST_JOBS_BROKER_PREFIX": prefix,
    } | faults
    with log.open("w", encoding="utf-8") as output:
        child = subprocess.Popen(
            [sys.executable, "-m", "celery", "-A", "tests.integration.jobs_worker:celery_app",
             "worker", "--pool=prefork", "--concurrency=1", "--loglevel=INFO",
             f"--hostname={label}@%h", "--without-mingle", "--without-gossip",
             "--without-heartbeat"],
            env=env, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            _wait_for(lambda: " ready." in log.read_text(encoding="utf-8"), f"{label} startup",
                      log=log, worker=child)
            yield child, log
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait(timeout=5)


def _deliver_duplicate(job_id):
    with celery_app.connection_for_write() as connection:
        return celery_app.send_task(ANALYSIS_TASK, args=[str(job_id)], connection=connection).id


def _wait_for_delivery(worker, log, message_id):
    _wait_for(
        lambda: f"[{message_id}] succeeded" in log.read_text(encoding="utf-8"),
        "duplicate delivery", log=log, worker=worker,
    )


def _job_at(database, job_id, state, attempt):
    with database.session() as db:
        job = db.get(AnalysisJob, job_id)
        if (job.state, job.attempt) == (state, attempt):
            return job
    return None


def _one_report(database, job_id):
    with database.session() as db:
        published = db.scalars(select(AnalysisReport).where(AnalysisReport.job_id == job_id)).one()
        assert db.scalar(select(func.count()).select_from(AnalysisFinding).where(
            AnalysisFinding.report_id == published.id,
        )) == 1
        return published.id


def test_duplicate_publication_and_killed_worker_recover_one_report(
    database, platform_database, tmp_path, job_id, broker,
):
    url, prefix, _ = broker
    marker = tmp_path / "finalize-blocked"
    with _worker(platform_database, tmp_path, "crash", url, prefix,
                 TEST_JOBS_BLOCK_REPORT=str(marker)) as (first, first_log):
        assert dispatch_once(database) == DispatchCounts(sent=1)
        _wait_for(lambda: marker.exists() and marker.read_text(encoding="utf-8") == "1",
                  "first attempt holding its report lease", log=first_log, worker=first)
        with _worker(platform_database, tmp_path, "survivor", url, prefix) as (second, second_log):
            _wait_for_delivery(second, second_log, _deliver_duplicate(job_id))
            assert _job_at(database, job_id, "RUNNING", 1)
            os.killpg(first.pid, signal.SIGKILL)
            assert first.wait(timeout=5) == -signal.SIGKILL

            stale = Lease(job_id, 1, Phase.REPORT_READY)
            with database.session() as db:
                job = db.get(AnalysisJob, job_id)
                job.lease_expires_at = func.clock_timestamp() - timedelta(seconds=1)
            with database.session() as db:
                assert not report.finalize(db, stale)
            assert reconcile_once(database) == ReconcileCounts(requeued=1)
            assert dispatch_once(database) == DispatchCounts(sent=1)
            _wait_for(lambda: _job_at(database, job_id, "COMPLETED", 2), "recovered report",
                      log=second_log, worker=second)
            report_id = _one_report(database, job_id)
            _wait_for_delivery(second, second_log, _deliver_duplicate(job_id))
            with database.session() as db:
                assert not report.finalize(db, stale)
            assert _one_report(database, job_id) == report_id


class _RedisRelay(socketserver.ThreadingTCPServer):
    daemon_threads = True


class _RelayConnection(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.online.is_set():
            return
        try:
            with socket.create_connection(self.server.upstream, timeout=2) as upstream:
                upstream.settimeout(2)
                self.request.settimeout(2)
                peers = {self.request: upstream, upstream: self.request}
                while self.server.online.is_set():
                    readable, _, _ = io_select.select(list(peers), [], [], 0.1)
                    for origin in readable:
                        block = origin.recv(65536)
                        if not block:
                            return
                        peers[origin].sendall(block)
        except OSError:
            return


@contextmanager
def _redis_relay(url):
    # Isolate the outage from the shared Redis service used by other integration tests.
    endpoint = urlsplit(url)
    with _RedisRelay(("127.0.0.1", 0), _RelayConnection) as relay:
        relay.upstream = (endpoint.hostname, endpoint.port or 6379)
        relay.online = Event()
        userinfo = endpoint.netloc.rpartition("@")[0]
        host = f"127.0.0.1:{relay.server_address[1]}"
        proxy_url = endpoint._replace(netloc=f"{userinfo}@{host}" if userinfo else host).geturl()
        thread = Thread(target=relay.serve_forever, daemon=True)
        thread.start()
        try:
            yield proxy_url, relay.online
        finally:
            relay.online.clear()
            relay.shutdown()
            thread.join(timeout=3)


def test_redis_outage_and_queue_loss_republish_to_real_worker(
    database, platform_database, tmp_path, job_id, broker, monkeypatch,
):
    url, prefix, redis = broker
    with _redis_relay(url) as (endpoint, online):
        monkeypatch.setenv("CELERY_BROKER_URL", endpoint)
        assert dispatch_once(database) == DispatchCounts(broker_failures=1)
        assert _job_at(database, job_id, "QUEUED", 0)
        with database.session() as db:
            event = db.scalars(select(OutboxEvent).where(OutboxEvent.job_id == job_id)).one()
            assert event.dispatch_attempts == 1 and event.sent_at is None
            assert event.available_at > db.scalar(select(func.clock_timestamp()))
            event.available_at = func.clock_timestamp() - timedelta(seconds=1)

        online.set()
        assert dispatch_once(database) == DispatchCounts(sent=1)
        # Drop only this test's queue after a successful publish.
        assert redis.delete(prefix + ANALYSIS_QUEUE) == 1
        with database.session() as db:
            now = db.scalar(select(func.clock_timestamp()))
            old = now - QUEUED_STALE_AFTER - timedelta(seconds=1)
            event = db.scalars(select(OutboxEvent).where(OutboxEvent.job_id == job_id)).one()
            event.sent_at = old
            db.get(AnalysisJob, job_id).updated_at = old

        with _worker(platform_database, tmp_path, "recovered", endpoint, prefix) as (child, log):
            assert reconcile_once(database) == ReconcileCounts(republished=1)
            assert dispatch_once(database) == DispatchCounts(sent=1)
            _wait_for(lambda: _job_at(database, job_id, "COMPLETED", 1), "republished report",
                      log=log, worker=child)
            _one_report(database, job_id)


def test_real_worker_delays_retries_and_fails_with_sanitized_code(
    database, platform_database, tmp_path, job_id, broker,
):
    url, prefix, _ = broker
    with _worker(platform_database, tmp_path, "retry", url, prefix,
                 TEST_JOBS_RETRY="1") as (child, log):
        for attempt in range(1, MAX_JOB_ATTEMPTS + 1):
            assert dispatch_once(database) == DispatchCounts(sent=1)
            if attempt == MAX_JOB_ATTEMPTS:
                break
            _wait_for(lambda: _job_at(database, job_id, "QUEUED", attempt),
                      f"queued retry {attempt}", log=log, worker=child)
            with database.session() as db:
                event = db.scalar(select(OutboxEvent).where(
                    OutboxEvent.job_id == job_id, OutboxEvent.sequence == attempt,
                ))
                delay = (event.available_at - event.created_at).total_seconds()
                assert RETRY_DELAYS[attempt - 1] <= delay < RETRY_DELAYS[attempt - 1] + 2
                # Keep the retry future-dated during the duplicate delivery assertion.
                event.available_at = func.clock_timestamp() + timedelta(minutes=1)
            assert dispatch_once(database) == DispatchCounts()
            _wait_for_delivery(child, log, _deliver_duplicate(job_id))
            assert _job_at(database, job_id, "QUEUED", attempt)
            with database.session() as db:
                event = db.scalar(select(OutboxEvent).where(
                    OutboxEvent.job_id == job_id, OutboxEvent.sequence == attempt,
                ))
                event.available_at = func.clock_timestamp() - timedelta(seconds=1)

        failed = _wait_for(lambda: _job_at(database, job_id, "FAILED", MAX_JOB_ATTEMPTS),
                           "exhausted retry budget", log=log, worker=child)
        assert failed.error_code == "temporary_worker_failure"
        assert failed.finished_at is not None and failed.lease_expires_at is None
        assert "private-test-diagnostic" not in log.read_text(encoding="utf-8")
        with database.session() as db:
            report_id = db.scalar(select(AnalysisReport.id).where(AnalysisReport.job_id == job_id))
            assert report_id is None
        assert reconcile_once(database) == ReconcileCounts()
        assert dispatch_once(database) == DispatchCounts()
