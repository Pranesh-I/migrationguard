"""Store scoped runner credentials and fenced sandbox results."""

import sqlalchemy as sa
from alembic import op

revision = "0011_runner_broker"
down_revision = "0010_static_analysis_result"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "runner_credentials",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_runner_credentials_environment_scope",
        ),
        sa.CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash"),
    )
    op.create_index("ix_runner_credentials_environment", "runner_credentials",
                    ["org_id", "project_id", "environment_id"])
    op.add_column("sandbox_runs", sa.Column("runner_credential_id", sa.Uuid()))
    op.add_column("sandbox_runs", sa.Column("lease_id", sa.Uuid()))
    op.add_column("sandbox_runs", sa.Column("lease_expires_at", sa.DateTime(timezone=True)))
    op.add_column("sandbox_runs", sa.Column("result_sha256", sa.String(64)))
    op.create_foreign_key(
        "fk_sandbox_runs_runner_credential_id_runner_credentials",
        "sandbox_runs", "runner_credentials", ["runner_credential_id"], ["id"],
    )
    op.create_check_constraint(
        op.f("ck_sandbox_runs_runner_lease"), "sandbox_runs",
        "(runner_credential_id IS NULL AND lease_id IS NULL AND lease_expires_at IS NULL) OR "
        "(runner_credential_id IS NOT NULL AND lease_id IS NOT NULL "
        "AND lease_expires_at IS NOT NULL AND started_at IS NOT NULL "
        "AND started_at < lease_expires_at AND status <> 'QUEUED')",
    )
    op.create_check_constraint(
        op.f("ck_sandbox_runs_result_sha256"), "sandbox_runs",
        "result_sha256 IS NULL OR (result_sha256 ~ '^[0-9a-f]{64}$' AND result IS NOT NULL "
        "AND lease_id IS NOT NULL AND status IN ('PASSED', 'FAILED', 'ERROR'))",
    )
    op.create_index("ix_sandbox_runs_runner_lease", "sandbox_runs",
                    ["runner_credential_id", "lease_expires_at"])


def downgrade() -> None:
    op.drop_index("ix_sandbox_runs_runner_lease", table_name="sandbox_runs")
    for name in ("ck_sandbox_runs_result_sha256", "ck_sandbox_runs_runner_lease"):
        op.drop_constraint(op.f(name), "sandbox_runs", type_="check")
    op.drop_constraint(
        "fk_sandbox_runs_runner_credential_id_runner_credentials", "sandbox_runs",
        type_="foreignkey",
    )
    for name in ("result_sha256", "lease_expires_at", "lease_id", "runner_credential_id"):
        op.drop_column("sandbox_runs", name)
    op.drop_table("runner_credentials")
