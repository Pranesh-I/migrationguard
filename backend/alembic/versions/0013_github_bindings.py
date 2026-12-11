"""Store organization-scoped GitHub repository and baseline bindings."""

import sqlalchemy as sa
from alembic import op

revision = "0013_github_bindings"
down_revision = "0012_sandbox_continuation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "github_bindings",
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("base_branch", sa.String(255), nullable=False),
        sa.Column("sql_directory", sa.String(255), nullable=False),
        sa.Column("baseline_snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.PrimaryKeyConstraint("environment_id"),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_github_bindings_environment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id", "baseline_snapshot_id"],
            ["schema_snapshots.org_id", "schema_snapshots.project_id",
             "schema_snapshots.environment_id", "schema_snapshots.id"],
            name="fk_github_bindings_baseline_scope",
        ),
        sa.UniqueConstraint(
            "installation_id", "repository_id", "base_branch",
            name="uq_github_bindings_repository_branch",
        ),
        sa.CheckConstraint(
            "installation_id > 0 AND repository_id > 0",
            name=op.f("ck_github_bindings_positive_github_ids"),
        ),
    )


def downgrade() -> None:
    op.drop_table("github_bindings")
