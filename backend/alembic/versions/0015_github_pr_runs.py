"""Schedule and reconcile durable GitHub pull request generations."""

import sqlalchemy as sa
from alembic import op

revision = "0015_github_pr_runs"
down_revision = "0014_github_delivery_intake"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("github_bindings", sa.Column("approved_by", sa.Uuid()))
    op.add_column("github_bindings", sa.Column("scan_page", sa.Integer(), nullable=False,
                                               server_default="1"))
    op.add_column("github_bindings", sa.Column("scanned_at", sa.DateTime(timezone=True)))
    op.execute(
        "UPDATE github_bindings b SET approved_by = (SELECT a.actor_user_id "
        "FROM audit_events a WHERE a.org_id = b.org_id AND a.target_id = b.environment_id::text "
        "AND a.action = 'github_binding.saved' ORDER BY a.created_at DESC, a.id DESC LIMIT 1)"
    )
    op.add_column("github_delivery_outbox", sa.Column("retry_after", sa.DateTime(timezone=True)))
    op.drop_constraint(op.f("ck_migrations_source"), "migrations", type_="check")
    op.create_check_constraint(
        op.f("ck_migrations_source"), "migrations", "source IN ('upload', 'github')",
    )
    op.create_table(
        "github_pr_runs",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("baseline_snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("pull_number", sa.BigInteger(), nullable=False),
        sa.Column("base_branch", sa.String(255), nullable=False),
        sa.Column("head_sha", sa.String(40), nullable=False),
        sa.Column("base_sha", sa.String(40), nullable=False),
        sa.Column("input_key", sa.String(64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(12), nullable=False),
        sa.Column("reason", sa.String(64)),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("analysis_jobs.id"), unique=True),
        sa.Column("request_id", sa.Uuid(), sa.ForeignKey("github_deliveries.id"), unique=True),
        sa.Column("check_run_id", sa.BigInteger()),
        sa.Column("check_retry_at", sa.DateTime(timezone=True)),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("superseded_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id", "baseline_snapshot_id"],
            ["schema_snapshots.org_id", "schema_snapshots.project_id",
             "schema_snapshots.environment_id", "schema_snapshots.id"],
            name="fk_github_pr_runs_baseline_scope",
        ),
        sa.UniqueConstraint("installation_id", "repository_id", "pull_number", "generation"),
        sa.CheckConstraint("generation > 0", name=op.f("ck_github_pr_runs_generation")),
        sa.CheckConstraint(
            "(outcome = 'scheduled' AND job_id IS NOT NULL AND reason IS NULL) OR "
            "(outcome = 'no_sql' AND job_id IS NULL AND reason IS NULL) OR "
            "(outcome = 'review' AND job_id IS NULL AND reason IS NOT NULL)",
            name=op.f("ck_github_pr_runs_outcome"),
        ),
    )
    op.create_index(
        "uq_github_pr_runs_active", "github_pr_runs",
        ["installation_id", "repository_id", "pull_number"],
        unique=True, postgresql_where=sa.text("superseded_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("github_pr_runs")
    op.drop_column("github_delivery_outbox", "retry_after")
    op.drop_column("github_bindings", "scanned_at")
    op.drop_column("github_bindings", "scan_page")
    op.drop_column("github_bindings", "approved_by")
    # Older versions expose the same SQL bundles as uploads.
    op.execute("UPDATE migrations SET source = 'upload' WHERE source = 'github'")
    op.drop_constraint(op.f("ck_migrations_source"), "migrations", type_="check")
    op.create_check_constraint(op.f("ck_migrations_source"), "migrations", "source = 'upload'")
