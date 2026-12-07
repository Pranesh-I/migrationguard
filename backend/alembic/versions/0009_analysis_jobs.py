"""Persist analysis inputs, jobs, reports, outbox events, and sandbox runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_analysis_jobs"
down_revision = "0008_runtime_telemetry"
branch_labels = None
depends_on = None

SCOPE = ("org_id", "project_id", "environment_id")
MIGRATION_SCOPE_KEY = "uq_migrations_org_id_project_id_environment_id_id"


def _id():
    return sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid())


def _uuid_columns(*names):
    return [sa.Column(name, sa.Uuid(), nullable=False) for name in names]


def _timestamp(name, *, default=False, nullable=False):
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def _scope_fk(column, table, name):
    return sa.ForeignKeyConstraint(
        [*SCOPE, column], [f"{table}.{key}" for key in (*SCOPE, "id")], name=name,
    )


def upgrade() -> None:
    op.create_unique_constraint(op.f(MIGRATION_SCOPE_KEY), "migrations", [*SCOPE, "id"])
    op.create_table(
        "analysis_evidence_snapshots",
        _id(), *_uuid_columns(*SCOPE, "migration_id", "baseline_id"),
        _timestamp("cutoff_at"), _timestamp("created_at", default=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("fixture_sha256", sa.String(64)),
        sa.Column("rules_version", sa.String(64), nullable=False),
        sa.Column("engine_version", sa.String(64), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint(*SCOPE, "id"),
        _scope_fk("migration_id", "migrations", "fk_analysis_evidence_migration_scope"),
        _scope_fk("baseline_id", "schema_snapshots", "fk_analysis_evidence_baseline_scope"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        sa.CheckConstraint("fixture_sha256 ~ '^[0-9a-f]{64}$'", name="fixture_sha256"),
        sa.CheckConstraint("jsonb_typeof(evidence) = 'object'", name="evidence_object"),
    )
    op.create_index(
        "ix_analysis_evidence_migration", "analysis_evidence_snapshots", [*SCOPE, "migration_id"],
    )
    op.create_index(
        "ix_analysis_evidence_baseline", "analysis_evidence_snapshots", [*SCOPE, "baseline_id"],
    )
    op.create_table(
        "analysis_jobs",
        _id(), *_uuid_columns(*SCOPE, "evidence_snapshot_id", "requested_by"),
        sa.Column("input_key", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("rerun_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(12), nullable=False, server_default="QUEUED"),
        sa.Column("phase", sa.String(32)),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(64)),
        _timestamp("lease_expires_at", nullable=True),
        _timestamp("heartbeat_at", nullable=True),
        _timestamp("created_at", default=True),
        _timestamp("updated_at", default=True),
        _timestamp("finished_at", nullable=True),
        _scope_fk("evidence_snapshot_id", "analysis_evidence_snapshots",
                  "fk_analysis_jobs_evidence_scope"),
        sa.ForeignKeyConstraint(
            ["org_id", "requested_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_analysis_jobs_requester_membership",
        ),
        sa.UniqueConstraint(*SCOPE, "idempotency_key", name="uq_analysis_jobs_scope_idempotency"),
        sa.CheckConstraint("input_key ~ '^[0-9a-f]{64}$'", name="input_key"),
        sa.CheckConstraint("attempt >= 0 AND rerun_generation >= 0", name="generations"),
        sa.CheckConstraint(
            "(state = 'QUEUED' AND finished_at IS NULL AND lease_expires_at IS NULL) OR "
            "(state = 'RUNNING' AND finished_at IS NULL AND lease_expires_at IS NOT NULL "
            " AND attempt > 0 AND phase IS NOT NULL) OR "
            "(state IN ('COMPLETED', 'FAILED') AND finished_at IS NOT NULL "
            " AND lease_expires_at IS NULL AND attempt > 0)",
            name="lifecycle",
        ),
        sa.CheckConstraint(
            "(state <> 'FAILED' OR error_code IS NOT NULL) AND "
            "(state <> 'COMPLETED' OR error_code IS NULL)", name="terminal_error",
        ),
    )
    op.create_index(
        "ix_analysis_jobs_environment_history", "analysis_jobs", [*SCOPE, "created_at", "id"],
    )
    op.create_index("ix_analysis_jobs_evidence", "analysis_jobs", [*SCOPE, "evidence_snapshot_id"])
    op.create_index("ix_analysis_jobs_input_key", "analysis_jobs", [*SCOPE, "input_key"])
    op.create_index(
        "ix_analysis_jobs_queued", "analysis_jobs", ["updated_at", "id"],
        postgresql_where=sa.text("state = 'QUEUED'"),
    )
    op.create_index(
        "ix_analysis_jobs_expired_lease", "analysis_jobs", ["lease_expires_at", "id"],
        postgresql_where=sa.text("state = 'RUNNING'"),
    )
    op.create_table(
        "analysis_reports",
        _id(), sa.Column("job_id", sa.Uuid(), sa.ForeignKey("analysis_jobs.id"),
                         nullable=False, unique=True),
        _timestamp("created_at", default=True),
        sa.Column("max_severity", sa.String(8), nullable=False),
        sa.Column("coverage", sa.String(8), nullable=False),
        sa.Column("rehearsal", sa.String(7), nullable=False),
        sa.Column("verdict", sa.String(6), nullable=False),
        sa.Column("coverage_reasons", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("verdict_reasons", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.CheckConstraint("max_severity IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="severity"),
        sa.CheckConstraint("coverage IN ('OBSERVED','UNKNOWN')", name="coverage"),
        sa.CheckConstraint("rehearsal IN ('PASSED','FAILED','SKIPPED','ERROR')", name="rehearsal"),
        sa.CheckConstraint("verdict IN ('PASS','REVIEW','BLOCK')", name="verdict"),
        sa.CheckConstraint(
            "jsonb_typeof(coverage_reasons) = 'array' AND jsonb_typeof(verdict_reasons) = 'array'",
            name="reason_arrays",
        ),
    )
    op.create_table(
        "analysis_findings",
        _id(),
        sa.Column("report_id", sa.Uuid(), sa.ForeignKey("analysis_reports.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.String(128), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("report_id", "position"),
        sa.CheckConstraint("position >= 0", name="position"),
        sa.CheckConstraint("severity IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="severity"),
        sa.CheckConstraint("jsonb_typeof(details) = 'object'", name="details_object"),
    )
    op.create_table(
        "outbox_events",
        _id(), sa.Column("job_id", sa.Uuid(), sa.ForeignKey("analysis_jobs.id"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dispatch_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_token", sa.Uuid()),
        _timestamp("created_at", default=True),
        _timestamp("available_at", default=True),
        _timestamp("lease_expires_at", nullable=True),
        _timestamp("sent_at", nullable=True),
        sa.UniqueConstraint("job_id", "kind", "sequence"),
        sa.CheckConstraint(
            "kind IN ('ANALYSIS_QUEUED','ANALYSIS_CONTINUATION','GITHUB_PUBLICATION')",
            name="kind",
        ),
        sa.CheckConstraint("sequence >= 0 AND dispatch_attempts >= 0", name="counters"),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL) AND "
            "(sent_at IS NULL OR lease_token IS NULL)", name="lease",
        ),
    )
    op.create_index(
        "ix_outbox_events_due", "outbox_events", ["available_at", "id"],
        postgresql_where=sa.text("sent_at IS NULL"),
    )
    op.create_table(
        "sandbox_runs",
        _id(), sa.Column("job_id", sa.Uuid(), sa.ForeignKey("analysis_jobs.id"), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(7), nullable=False, server_default="QUEUED"),
        _timestamp("created_at", default=True),
        _timestamp("started_at", nullable=True),
        _timestamp("finished_at", nullable=True),
        sa.Column("result", postgresql.JSONB(none_as_null=True)),
        sa.UniqueConstraint("job_id", "attempt"),
        sa.CheckConstraint("attempt > 0", name="attempt"),
        sa.CheckConstraint(
            "(status = 'QUEUED' AND started_at IS NULL AND finished_at IS NULL) OR "
            "(status = 'RUNNING' AND started_at IS NOT NULL AND finished_at IS NULL) OR "
            "(status IN ('PASSED','FAILED','ERROR') AND finished_at IS NOT NULL "
            " AND (started_at IS NULL OR finished_at >= started_at) "
            " AND (status = 'ERROR' OR started_at IS NOT NULL))",
            name="lifecycle",
        ),
        sa.CheckConstraint("jsonb_typeof(result) = 'object'", name="result_object"),
    )
    op.create_index("ix_sandbox_runs_queue", "sandbox_runs", ["status", "created_at", "id"])
    op.execute("""
        CREATE FUNCTION protect_analysis_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'analysis evidence snapshots are immutable'
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER analysis_evidence_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON analysis_evidence_snapshots
        FOR EACH STATEMENT EXECUTE FUNCTION protect_analysis_evidence()
    """)
    op.execute("""
        CREATE FUNCTION protect_analysis_job_inputs() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'analysis job inputs are immutable'
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER analysis_job_inputs_immutable BEFORE UPDATE ON analysis_jobs
        FOR EACH ROW WHEN (
            (OLD.id, OLD.org_id, OLD.project_id, OLD.environment_id, OLD.evidence_snapshot_id,
             OLD.requested_by, OLD.input_key, OLD.idempotency_key, OLD.rerun_generation,
             OLD.created_at)
            IS DISTINCT FROM
            (NEW.id, NEW.org_id, NEW.project_id, NEW.environment_id, NEW.evidence_snapshot_id,
             NEW.requested_by, NEW.input_key, NEW.idempotency_key, NEW.rerun_generation,
             NEW.created_at)
        ) EXECUTE FUNCTION protect_analysis_job_inputs()
    """)


def downgrade() -> None:
    op.drop_table("sandbox_runs")
    op.drop_table("outbox_events")
    op.drop_table("analysis_findings")
    op.drop_table("analysis_reports")
    op.drop_table("analysis_jobs")
    op.drop_table("analysis_evidence_snapshots")
    op.drop_constraint(op.f(MIGRATION_SCOPE_KEY), "migrations", type_="unique")
    op.execute("DROP FUNCTION protect_analysis_job_inputs()")
    op.execute("DROP FUNCTION protect_analysis_evidence()")
