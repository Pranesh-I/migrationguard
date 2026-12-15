"""Upgrade populated prior-release storage, preserving queued work and runtime grants."""

from contextlib import closing
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg import sql
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.orm import Session

from app.db.models import AnalysisJob, AnalysisReport, Membership, Organization, OutboxEvent, User
from app.db.session import Database
from app.jobs.worker import process_job
from tests.conftest import disposable_platform_database
from tests.integration.test_inventory_models import add, project_scope
from tests.integration.test_job_models import _evidence, _inputs

pytestmark = pytest.mark.integration


def test_populated_revision_0009_upgrades_and_finishes_existing_job():
    with disposable_platform_database(revision="0009_analysis_jobs") as platform:
        engine = create_engine(platform.runtime, hide_parameters=True)
        try:
            with Session(engine) as db, db.begin():
                suffix = uuid4().hex
                org = Organization(slug=f"upgrade-{suffix}")
                actor = User(
                    normalized_email=f"upgrade-{suffix}@example.test", password_hash="fixture",
                )
                add(db, org, actor)
                add(db, Membership(org_id=org.id, user_id=actor.id, role="developer"))
                scope = project_scope(db, org, "upgrade-fixture")
                frozen = _evidence(_inputs(db, scope, actor.id))
                add(db, frozen)
                # Core INSERT names only columns that existed in the prior schema.
                job = db.scalar(insert(AnalysisJob).values(
                    **{key: scope[key] for key in ("org_id", "project_id", "environment_id")},
                    evidence_snapshot_id=frozen.id, requested_by=actor.id,
                    input_key="e" * 64, idempotency_key="prior-release",
                ).returning(AnalysisJob.id))
                add(db, OutboxEvent(job_id=job, kind="ANALYSIS_QUEUED"))
                frozen_id, fingerprint, evidence = frozen.id, frozen.sha256, frozen.evidence
                org_id = org.id
            # Match production bootstrap's grants for tables created by the migrator.
            dsn = platform.migration.set(drivername="postgresql").render_as_string(
                hide_password=False,
            )
            with psycopg.connect(dsn) as connection:
                connection.execute(sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
                ).format(sql.Identifier(platform.runtime.username)))
            config = Config(Path(__file__).resolve().parents[2] / "alembic.ini")
            config.attributes["database_url"] = platform.migration
            command.upgrade(config, "head")
            command.upgrade(config, "head")  # A repeated deploy must be a no-op.
            owner = create_engine(platform.migration, hide_parameters=True)
            try:
                with owner.connect() as connection:
                    assert connection.scalar(text(
                        "SELECT version_num FROM migration_meta.alembic_version"
                    )) == ScriptDirectory.from_config(config).get_current_head()
            finally:
                owner.dispose()
            with Session(engine) as db:
                stored = db.get(AnalysisJob, job)
                assert (stored.state, stored.attempt, stored.static_result) == ("QUEUED", 0, None)
                assert stored.evidence_snapshot_id == frozen_id and stored.org_id == org_id
                assert db.scalar(text(
                    "SELECT sha256 FROM analysis_evidence_snapshots WHERE id=:id"
                ), {"id": frozen_id}) == fingerprint
                assert db.scalar(text(
                    "SELECT evidence FROM analysis_evidence_snapshots WHERE id=:id"
                ), {"id": frozen_id}) == evidence
                event = db.scalars(select(OutboxEvent).where(OutboxEvent.job_id == job)).one()
                assert (event.kind, event.sequence, event.sent_at) == ("ANALYSIS_QUEUED", 0, None)
                assert db.execute(text("SELECT count(*) FROM github_check_outbox")).scalar() == 0
            with closing(Database(platform.runtime)) as database:
                assert process_job(database, job)
                assert not process_job(database, job)
            with Session(engine) as db:
                assert db.get(AnalysisJob, job).state == "COMPLETED"
                assert len(list(db.scalars(select(AnalysisReport).where(
                    AnalysisReport.job_id == job,
                )))) == 1
        finally:
            engine.dispose()
