"""Store fenced static analysis output for report finalization."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010_static_analysis_result"
down_revision = "0009_analysis_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("analysis_jobs", sa.Column("static_result", JSONB(none_as_null=True)))
    op.create_check_constraint(
        op.f("ck_analysis_jobs_static_result_object"), "analysis_jobs",
        "jsonb_typeof(static_result) = 'object'",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_analysis_jobs_static_result_object"), "analysis_jobs", type_="check",
    )
    op.drop_column("analysis_jobs", "static_result")
