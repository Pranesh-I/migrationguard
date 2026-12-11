"""Exercise the worker-to-broker-to-report path under the durable job fence."""

import json
from datetime import timedelta
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.analysis.diff import compare_manifests
from app.analysis.schema import canonicalize_manifest
from app.db.models import AnalysisJob, AnalysisReport, OutboxEvent, SandboxRun
from app.db.session import Database
from app.jobs import worker
from app.jobs.dispatcher import dispatch_once
from app.jobs.leases import MAX_JOB_ATTEMPTS, Phase
from app.jobs.reconciler import reconcile_once
from tests.conftest import disposable_platform_database
from tests.integration.test_runner_broker import (
    BASE,
    IMAGE,
    bearer,
    issue,
    result_body,
    result_url,
    submit_with_fixture,
)
from tests.integration.test_schema_collector import (
    SHOPSPHERE_MIGRATIONS,
    isolated_target,
    run_collector,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def platform_database():
    with disposable_platform_database() as platform:
        yield platform


@pytest.fixture
def database(platform_database, auth_settings):
    auth_settings.runner_image_digest = IMAGE
    instance = Database(platform_database.runtime)
    try:
        yield instance
    finally:
        instance.close()


def _work(database, job_id):
    return worker.process_job(database, job_id, runner_image_digest=IMAGE)


def _claim(client, token):
    response = client.post(f"{BASE}/leases", headers=bearer(token))
    assert response.status_code == 200, response.text
    return response.json()


def _submit_result(client, token, lease, outcome):
    return client.post(
        result_url(lease["sandbox_run_id"]), headers=bearer(token),
        json=result_body(lease, result=outcome),
    )


def _success(lease, **fields):
    return {
        "status": "PASSED", "duration_ms": 10,
        "baseline_schema_sha256": lease["baseline_sha256"], "final_schema_sha256": "f" * 64,
        "schema_diff": {"total_changes": 0, "changes": []},
        "invariants": {
            "schema_matches": True, "fixture_integrity": True, "row_count_preserved": True,
        },
    } | fields


def _expire(engine, job_id):
    with Session(engine) as db, db.begin():
        db.get(AnalysisJob, job_id).lease_expires_at = func.clock_timestamp() - timedelta(seconds=1)


def _allow_due_retry(engine, job_id):
    with Session(engine) as db, db.begin():
        event = db.scalar(select(OutboxEvent).where(
            OutboxEvent.job_id == job_id, OutboxEvent.kind == "ANALYSIS_QUEUED",
        ).order_by(OutboxEvent.sequence.desc()).limit(1))
        assert event.available_at > db.scalar(select(func.clock_timestamp()))
        event.available_at = func.clock_timestamp() - timedelta(seconds=1)


def _catalog(dsn):
    captured = run_collector(dsn, "public")
    assert captured.returncode == 0, captured.stderr
    return json.loads(captured.stdout)


def test_golden_drop_rehearses_successfully_and_compatibility_stays_blocked(
    client, tenants, engine, platform_database, database, auth_settings,
):
    owner, _ = tenants
    token = issue(client, owner)
    sql = (SHOPSPHERE_MIGRATIONS / "01-drop-user-email.sql").read_text(encoding="utf-8")
    with isolated_target() as (collector_dsn, owner_dsn):
        before = _catalog(collector_dsn)
        job_id, baseline = submit_with_fixture(
            client, owner, platform_database, sql=sql, baseline_document=before,
        )

        def publish(identifier):
            assert identifier == job_id
            assert _work(database, identifier)

        assert dispatch_once(database, publish, batch_size=1).sent == 1
        assert not _work(database, job_id)
        with Session(engine) as db:
            row = db.get(AnalysisJob, job_id)
            assert (row.state, row.phase, row.attempt) == ("RUNNING", Phase.REHEARSAL, 1)
            [run] = db.scalars(select(SandboxRun).where(SandboxRun.job_id == job_id)).all()
            assert run.image_digest == IMAGE
            assert db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == job_id)) is None

        auth_settings.runner_image_digest = "sha256:" + "b" * 64
        assert client.post(f"{BASE}/leases", headers=bearer(token)).status_code == 204
        auth_settings.runner_image_digest = IMAGE
        lease = _claim(client, token)
        assert lease["baseline_sha256"] == baseline["sha256"]
        assert lease["files"][0]["sql_text"] == sql
        with psycopg.connect(owner_dsn, autocommit=True) as target:
            rows = target.execute("SELECT count(*) FROM public.users").fetchone()
            target.execute(lease["files"][0]["sql_text"])
            assert target.execute("SELECT count(*) FROM public.users").fetchone() == rows
        after = _catalog(collector_dsn)

    changes = compare_manifests(before, after)
    assert any(item.name == "email" and item.operation == "removed" for item in changes)
    outcome = _success(
        lease, final_schema_sha256=canonicalize_manifest(json.dumps(after).encode()).sha256,
        schema_diff={"total_changes": len(changes), "changes": [
            {"schema_name": item.schema, "table": item.table, "name": item.name,
             "object_type": item.object_type, "operation": item.operation}
            for item in changes
        ]},
    )
    bad = outcome | {"baseline_schema_sha256": "b" * 64}
    assert _submit_result(client, token, lease, bad).status_code == 422
    receipt = _submit_result(client, token, lease, outcome)
    assert receipt.status_code == 200, receipt.text
    assert _submit_result(client, token, lease, outcome).json() == receipt.json()
    with Session(engine) as db:
        [event] = db.scalars(select(OutboxEvent).where(
            OutboxEvent.job_id == job_id, OutboxEvent.kind == "ANALYSIS_CONTINUATION",
        )).all()
        assert (event.sequence, event.sent_at) == (1, None)
    assert dispatch_once(database, publish, batch_size=1).sent == 1
    assert not _work(database, job_id)
    assert _submit_result(client, token, lease, outcome).json() == receipt.json()
    with Session(engine) as db:
        [report] = db.scalars(select(AnalysisReport).where(AnalysisReport.job_id == job_id)).all()
        assert (report.rehearsal, report.verdict) == ("PASSED", "BLOCK")
        assert "high_or_critical_severity" in report.verdict_reasons
        run = db.get(SandboxRun, UUID(lease["sandbox_run_id"]))
        assert run.result_sha256 == receipt.json()["result_sha256"]
        assert db.get(AnalysisJob, job_id).attempt == 1


def test_receipt_from_expired_attempt_cannot_finalize_or_resume(
    client, tenants, engine, platform_database, database,
):
    owner, _ = tenants
    token = issue(client, owner)
    job_id, _ = submit_with_fixture(client, owner, platform_database)
    assert _work(database, job_id)
    lease = _claim(client, token)
    outcome = _success(lease)
    assert _submit_result(client, token, lease, outcome).status_code == 200

    _expire(engine, job_id)
    assert not _work(database, job_id)
    assert reconcile_once(database).requeued == 1
    assert _submit_result(client, token, lease, outcome).status_code == 409
    assert not _work(database, job_id)
    _allow_due_retry(engine, job_id)
    assert _work(database, job_id)
    new_lease = _claim(client, token)
    assert new_lease["attempt"] == 2 and new_lease["sandbox_run_id"] != lease["sandbox_run_id"]
    with Session(engine) as db:
        assert db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == job_id)) is None


def test_runner_outage_is_bounded_and_retires_each_expired_sandbox(
    client, tenants, engine, platform_database, database,
):
    owner, _ = tenants
    job_id, _ = submit_with_fixture(client, owner, platform_database)
    for attempt in range(1, MAX_JOB_ATTEMPTS + 1):
        if attempt > 1:
            assert not _work(database, job_id)
            _allow_due_retry(engine, job_id)
        assert _work(database, job_id)
        _expire(engine, job_id)
        counts = reconcile_once(database)
        assert (counts.requeued, counts.failed) == (
            (1, 0) if attempt < MAX_JOB_ATTEMPTS else (0, 1)
        )

    assert not _work(database, job_id)
    with Session(engine) as db:
        job = db.get(AnalysisJob, job_id)
        assert (job.state, job.attempt, job.error_code) == (
            "FAILED", MAX_JOB_ATTEMPTS, "attempts_exhausted",
        )
        runs = db.scalars(select(SandboxRun).where(
            SandboxRun.job_id == job_id,
        ).order_by(SandboxRun.attempt)).all()
        assert [run.attempt for run in runs] == list(range(1, MAX_JOB_ATTEMPTS + 1))
        assert all(run.status == "ERROR" and run.finished_at is not None for run in runs)
        assert db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == job_id)) is None


def test_retryable_runner_failure_requires_the_original_receipt(
    client, tenants, engine, platform_database, database,
):
    owner, _ = tenants
    token = issue(client, owner)
    job_id, _ = submit_with_fixture(client, owner, platform_database)
    assert _work(database, job_id)
    lease = _claim(client, token)
    failure = {"status": "ERROR", "duration_ms": 10, "error_code": "retryable_infrastructure"}
    assert _submit_result(client, token, lease, failure).status_code == 200
    run_id = UUID(lease["sandbox_run_id"])
    with Session(engine) as db, db.begin():
        run = db.get(SandboxRun, run_id)
        accepted = run.result
        run.result = accepted | {"duration_ms": 11}
    assert not _work(database, job_id)
    with Session(engine) as db, db.begin():
        run = db.get(SandboxRun, run_id)
        run.result = accepted
    assert _work(database, job_id)
    with Session(engine) as db:
        job = db.get(AnalysisJob, job_id)
        assert (job.state, job.phase, job.attempt, job.error_code) == (
            "QUEUED", Phase.EVIDENCE, 1, "temporary_worker_failure",
        )
        assert db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == job_id)) is None
