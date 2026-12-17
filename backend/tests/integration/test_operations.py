"""Real PostgreSQL drills for retention, active jobs, tenant access and aggregate signals."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db.models import (
    AnalysisEvidenceSnapshot,
    AnalysisJob,
    AnalysisReport,
    Migration,
    MigrationFile,
    Project,
)
from app.db.session import Database
from app.jobs.operational_status import collect
from app.jobs.retention import retain
from app.jobs.worker import process_job
from tests.conftest import disposable_platform_database
from tests.integration.browser import browser_headers, use_session
from tests.integration.test_analysis_submission import _baseline
from tests.integration.test_job_reports import _upload_job

pytestmark = pytest.mark.integration


@contextmanager
def session(url):
    database = Database(url, 10)
    try:
        with Session(database.engine) as db:
            yield db
    finally:
        database.close()


@pytest.fixture
def platform_database():
    with disposable_platform_database() as platform:
        yield platform


def test_retention_protects_live_work_then_expires_only_content(
    client, tenants, platform_database, database_state, caplog
):
    owner, foreign = tenants
    use_session(client, owner.developer["token"])
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    pending = _upload_job(client, owner)
    database = Database(platform_database.runtime)
    now = datetime.now(UTC) + timedelta(days=181)
    with session(platform_database.migration) as db, db.begin():
        state = retain(db, apply=True, now=now)
        assert state["counts"]["migrations"] == state["counts"]["frozen_inputs"] == 0
    assert process_job(database, UUID(pending["job_id"]))
    use_session(client, owner.developer["token"])
    job = client.get(pending["status_url"]).json()
    report_url = "/api/v1/reports/" + job["report_id"]
    original = client.get(report_url).json()
    with session(platform_database.migration) as db, db.begin():
        source = db.get(AnalysisJob, UUID(pending["job_id"]))
        frozen = db.get(AnalysisEvidenceSnapshot, source.evidence_snapshot_id)
        migration = db.get(Migration, frozen.migration_id)
        identifiers = frozen.id, migration.id, frozen.sha256, migration.sha256
        # A pending durable publication protects the whole project even after analysis finishes.
        assert retain(db, apply=True, now=now)["counts"]["migrations"] == 0
        db.execute(
            text(
                "UPDATE outbox_events SET sent_at=statement_timestamp(), "
                "lease_token=NULL, lease_expires_at=NULL WHERE job_id=:job"
            ),
            {"job": source.id},
        )
    before = database_state()
    with session(platform_database.migration) as db, db.begin():
        preview = retain(db, now=now)
        assert preview["counts"]["migrations"] == preview["counts"]["frozen_inputs"] == 1
    assert database_state() == before
    with session(platform_database.migration) as db, db.begin():
        applied = retain(db, apply=True, now=now)
        assert applied["counts"]["report_details"] == 1
        frozen, migration = (
            db.get(AnalysisEvidenceSnapshot, identifiers[0]),
            db.get(Migration, identifiers[1]),
        )
        assert frozen.sha256 == identifiers[2] and migration.sha256 == identifiers[3]
        assert frozen.evidence == {} and frozen.inputs_expired_at is not None
        assert all(
            row.sql_text == ""
            for row in db.scalars(
                select(MigrationFile).where(MigrationFile.migration_id == migration.id)
            )
        )
        assert db.get(AnalysisReport, UUID(job["report_id"])).verdict == original["verdict"]
    assert client.get(report_url).status_code == 410
    assert client.get("/api/v1/migrations/" + str(identifiers[1])).status_code == 410
    assert client.get(pending["status_url"]).headers["X-Can-Rerun"] == "false"
    rejected = client.post(pending["status_url"] + "/rerun", headers=browser_headers(client))
    assert rejected.status_code == 409 and rejected.json()["code"] == "inputs_expired"
    use_session(client, foreign.admin["token"])
    assert client.get(report_url).status_code == 404
    with session(platform_database.migration) as db, db.begin():
        assert retain(db, apply=True, now=now)["counts"]["migrations"] == 0
    database.close()


def test_owner_retention_does_not_weaken_immutability(client, tenants, platform_database):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    _upload_job(client, owner)
    for url in (platform_database.runtime, platform_database.migration):
        with session(url) as db:
            db.execute(text("SET LOCAL migrationguard.retention='on'"))
            with pytest.raises(DBAPIError):
                db.execute(text("UPDATE migrations SET sha256=repeat('f',64)"))
            db.rollback()
    with session(platform_database.runtime) as db:
        db.execute(text("SET LOCAL migrationguard.retention='on'"))
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "UPDATE analysis_evidence_snapshots SET evidence='{}', "
                    "inputs_expired_at=statement_timestamp()"
                )
            )
        db.rollback()


def test_project_lock_skips_retention_and_signals_are_private(client, tenants, platform_database):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    pending = _upload_job(client, owner)
    with session(platform_database.runtime) as db:
        metrics = collect(db)
        assert metrics["queued"] >= 1 and metrics["versions_without_heartbeat"] >= 1
        assert owner.org not in json.dumps(metrics) and pending["job_id"] not in json.dumps(metrics)
    with session(platform_database.migration) as first, first.begin():
        first.scalar(
            select(Project).where(Project.id == UUID(owner.inventory.project_id)).with_for_update()
        )
        with session(platform_database.migration) as second, second.begin():
            result = retain(second, apply=True, now=datetime.now(UTC) + timedelta(days=100))
            assert result["counts"]["migrations"] == 0


@pytest.mark.parametrize("batch", [0, 1001])
def test_retention_refuses_unbounded_batches(platform_database, batch):
    with session(platform_database.migration) as db:
        with pytest.raises(ValueError):
            retain(db, apply=True, batch=batch)


def test_paused_intake_preserves_existing_job_and_resumes(client, tenants, database_state):
    from tests.integration.test_analysis_submission import _submit
    from tests.integration.test_migration_bundles import upload

    owner, _ = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    migration = upload(
        client,
        owner,
        [{"path": "pause.sql", "sql": "ALTER TABLE public.users ADD COLUMN note text;"}],
    )
    before = database_state()
    client.app.state.settings.analysis_intake_paused = True
    try:
        rejected = _submit(client, migration)
        assert rejected.status_code == 503 and rejected.json()["code"] == "analysis_intake_paused"
        assert database_state() == before
    finally:
        client.app.state.settings.analysis_intake_paused = False
    assert _submit(client, migration).status_code == 202
