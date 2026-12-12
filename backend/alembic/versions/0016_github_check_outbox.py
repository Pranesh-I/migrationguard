"""Track durable GitHub check publications."""

import sqlalchemy as sa
from alembic import op

revision = "0016_github_check_outbox"
down_revision = "0015_github_pr_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "github_check_outbox",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("github_pr_runs.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("retry_after", sa.DateTime(timezone=True)),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    op.create_index(
        "ix_github_check_outbox_pending", "github_check_outbox", ["created_at", "run_id"],
        postgresql_where=sa.text("processed_at IS NULL"),
    )
    op.execute(
        "INSERT INTO github_check_outbox (run_id, retry_after, created_at) "
        "SELECT id, check_retry_at, created_at FROM github_pr_runs "
        "WHERE check_run_id IS NULL AND superseded_at IS NULL"
    )
    op.drop_column("github_pr_runs", "check_retry_at")


def downgrade() -> None:
    op.add_column("github_pr_runs", sa.Column("check_retry_at", sa.DateTime(timezone=True)))
    op.execute(
        "UPDATE github_pr_runs SET check_retry_at = outbox.retry_after "
        "FROM github_check_outbox AS outbox WHERE outbox.run_id = github_pr_runs.id "
        "AND outbox.processed_at IS NULL"
    )
    op.drop_table("github_check_outbox")
