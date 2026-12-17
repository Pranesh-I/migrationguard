from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError

from app.db.models import (
    AnalysisEvidenceSnapshot,
    AnalysisFinding,
    AnalysisJob,
    AnalysisReport,
    Migration,
    MigrationFile,
    OutboxEvent,
    SandboxRun,
    SchemaSnapshot,
)
from app.jobs.submit import ENGINE_VERSION
from tests.integration.test_inventory_models import add, reject
from tests.integration.test_inventory_models import db as db
from tests.integration.test_inventory_models import inventory as inventory

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)


def _inputs(db, scope, actor):
    scope = {key: scope[key] for key in ("org_id", "project_id", "environment_id")}
    baseline = SchemaSnapshot(
        **scope, imported_by=actor, source="collector", target_key="fixture",
        sha256="a" * 64, manifest={"schemas": [], "unsupported_features": []},
    )
    migration = Migration(
        **scope, submitted_by=actor, source="upload", sha256="b" * 64, file_count=1,
    )
    add(db, baseline, migration)
    add(db, MigrationFile(
        migration_id=migration.id, sequence=1, path="change.sql", sql_text="SELECT 1;",
        sha256=sha256(b"SELECT 1;").hexdigest(),
    ))
    return scope | {"migration_id": migration.id, "baseline_id": baseline.id}


def _evidence(inputs, **overrides):
    return AnalysisEvidenceSnapshot(**(inputs | {
        "cutoff_at": NOW, "sha256": "d" * 64, "rules_version": "postgresql-v1",
        "engine_version": ENGINE_VERSION,
        "evidence": {
            "format_version": 1, "baseline_snapshot_id": str(inputs["baseline_id"]),
            "baseline_sha256": "a" * 64, "evidence_as_of": NOW.isoformat(),
            "window_started_at": NOW.isoformat(), "items": [],
            "coverage": {"status": "OBSERVED", "reasons": [], "versions": []},
        },
    } | overrides))


def _job(snapshot, actor, **overrides):
    return AnalysisJob(**({
        "org_id": snapshot.org_id, "project_id": snapshot.project_id,
        "environment_id": snapshot.environment_id, "evidence_snapshot_id": snapshot.id,
        "requested_by": actor, "input_key": "e" * 64,
    } | overrides))


@pytest.fixture
def queued_job(db, inventory):
    scope, _, _, actor, _ = inventory
    frozen = _evidence(_inputs(db, scope, actor))
    add(db, frozen)
    job = _job(frozen, actor, idempotency_key="initial")
    add(db, job)
    add(db, OutboxEvent(job_id=job.id, kind="ANALYSIS_QUEUED"))
    return job, frozen


def test_job_and_single_queued_event_survive_commit(db, queued_job):
    job, frozen = queued_job
    job_id, evidence_id = job.id, frozen.id
    db.commit()

    stored = db.get(AnalysisJob, job_id)
    assert (stored.state, stored.attempt, stored.evidence_snapshot_id) == ("QUEUED", 0, evidence_id)
    evidence = db.get(AnalysisEvidenceSnapshot, evidence_id)
    assert db.get(Migration, evidence.migration_id).id == evidence.migration_id
    assert db.get(SchemaSnapshot, evidence.baseline_id).id == evidence.baseline_id
    assert evidence.cutoff_at == NOW and evidence.evidence["coverage"]["status"] == "OBSERVED"

    event = db.scalars(select(OutboxEvent).where(OutboxEvent.job_id == job_id)).one()
    assert (event.kind, event.sequence, event.sent_at) == ("ANALYSIS_QUEUED", 0, None)
    reject(
        db, OutboxEvent(job_id=stored.id, kind=event.kind),
        "uq_outbox_events_job_id_kind_sequence", "23505",
    )
    add(db, OutboxEvent(job_id=stored.id, kind=event.kind, sequence=1))


def test_database_freezes_job_inputs_and_evidence(db, queued_job):
    job, evidence = queued_job
    for statement, message in (
        (update(AnalysisEvidenceSnapshot).where(AnalysisEvidenceSnapshot.id == evidence.id)
         .values(evidence={}),
         "inputs are immutable; expiry requires the owner retention operation"),
        (delete(AnalysisEvidenceSnapshot).where(AnalysisEvidenceSnapshot.id == evidence.id),
         "analysis evidence snapshots are immutable"),
        (update(AnalysisJob).where(AnalysisJob.id == job.id).values(rerun_generation=41),
         "analysis job inputs are immutable"),
    ):
        with pytest.raises(DBAPIError, match=message) as exc, db.begin_nested():
            db.execute(statement)
        assert exc.value.orig.sqlstate == "42501"
    assert job.rerun_generation == 0 and evidence.evidence["coverage"]["status"] == "OBSERVED"


def test_analysis_inputs_cannot_mix_tenants_or_environments(db, inventory):
    home, other_project, foreign, actor, outsider = inventory
    original = _inputs(db, home, actor)
    elsewhere = _inputs(db, other_project, actor)
    outside = _inputs(db, foreign, outsider)
    for other in (elsewhere, outside):
        reject(db, _evidence(original, migration_id=other["migration_id"]),
               "fk_analysis_evidence_migration_scope")
        reject(db, _evidence(original, baseline_id=other["baseline_id"]),
               "fk_analysis_evidence_baseline_scope")

    frozen = _evidence(original)
    add(db, frozen)
    reject(db, _job(frozen, actor, environment_id=elsewhere["environment_id"]),
           "fk_analysis_jobs_evidence_scope")
    reject(db, _job(frozen, outsider), "fk_analysis_jobs_requester_membership")


def test_job_leases_and_terminal_states(db, queued_job):
    job, frozen = queued_job
    reject(db, _job(frozen, job.requested_by, idempotency_key="initial"),
           "uq_analysis_jobs_scope_idempotency", "23505")
    reject(db, _job(frozen, job.requested_by, state="RUNNING"),
           "ck_analysis_jobs_lifecycle", "23514")
    reject(db, _job(frozen, job.requested_by, state="FAILED", attempt=1, finished_at=NOW),
           "ck_analysis_jobs_terminal_error", "23514")

    job.state = "RUNNING"
    job.attempt = 1
    job.phase = "parse"
    job.lease_expires_at = NOW + timedelta(minutes=1)
    add(db, job)
    job.state = "QUEUED"
    job.lease_expires_at = None
    add(db, job)
    assert job.attempt == 1

    reject(db, OutboxEvent(job_id=job.id, kind="ANALYSIS_CONTINUATION", lease_expires_at=NOW),
           "ck_outbox_events_lease", "23514")
    reject(db, SandboxRun(job_id=job.id, attempt=1, status="RUNNING"),
           "ck_sandbox_runs_lifecycle", "23514")
    add(db, SandboxRun(job_id=job.id, attempt=1))
    reject(db, SandboxRun(job_id=job.id, attempt=1), "uq_sandbox_runs_job_id_attempt", "23505")


def test_database_rejects_duplicate_report_and_finding_position(db, queued_job):
    job, _ = queued_job
    job.state = "COMPLETED"
    job.attempt = 1
    job.finished_at = NOW
    add(db, job)
    attributes = {
        "job_id": job.id, "max_severity": "HIGH", "coverage": "UNKNOWN",
        "coverage_reasons": ["stale_heartbeat"], "rehearsal": "PASSED", "verdict": "BLOCK",
    }
    report = AnalysisReport(**attributes)
    add(db, report)
    reject(db, AnalysisReport(**attributes), "uq_analysis_reports_job_id", "23505")
    finding = {
        "report_id": report.id, "position": 0, "rule_id": "schema.drop_column",
        "severity": "HIGH", "details": {"source": {"path": "change.sql"}},
    }
    add(db, AnalysisFinding(**finding))
    reject(db, AnalysisFinding(**finding), "uq_analysis_findings_report_id_position", "23505")
