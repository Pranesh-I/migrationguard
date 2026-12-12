"""Store authenticated GitHub deliveries and their processing outbox."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014_github_delivery_intake"
down_revision = "0013_github_bindings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "github_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("body_sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("context", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False,
        ),
        sa.CheckConstraint(
            "installation_id > 0 AND repository_id > 0",
            name=op.f("ck_github_deliveries_positive_github_ids"),
        ),
        sa.CheckConstraint(
            "body_sha256 ~ '^[a-f0-9]{64}$'", name=op.f("ck_github_deliveries_body_sha256"),
        ),
    )
    op.create_table(
        "github_delivery_outbox",
        sa.Column(
            "delivery_id", sa.Uuid(), sa.ForeignKey("github_deliveries.id"), primary_key=True,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False,
        ),
    )
    op.create_index(
        "ix_github_delivery_outbox_pending", "github_delivery_outbox",
        ["created_at", "delivery_id"],
        postgresql_where=sa.text("processed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("github_delivery_outbox")
    op.drop_table("github_deliveries")
