"""Pin the runner image for worker-managed sandbox attempts."""

import sqlalchemy as sa
from alembic import op

revision = "0012_sandbox_continuation"
down_revision = "0011_runner_broker"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sandbox_runs", sa.Column("image_digest", sa.String(71)))
    op.create_check_constraint(
        op.f("ck_sandbox_runs_image_digest"), "sandbox_runs",
        "image_digest ~ '^sha256:[0-9a-f]{64}$'",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_sandbox_runs_image_digest"), "sandbox_runs", type_="check")
    op.drop_column("sandbox_runs", "image_digest")
