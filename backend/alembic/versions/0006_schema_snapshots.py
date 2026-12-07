"""Persist immutable schema snapshots and an environment-scoped baseline pointer."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_schema_snapshots"
down_revision = "0005_audit_controls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schema_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("environment_id", sa.Uuid(), nullable=False),
        sa.Column("imported_by", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("target_key", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schema_snapshots")),
        sa.UniqueConstraint(
            "org_id", "project_id", "environment_id", "id",
            name=op.f("uq_schema_snapshots_org_id_project_id_environment_id_id"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_schema_snapshots_environment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "imported_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_schema_snapshots_importer_membership",
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_schema_snapshots_sha256")),
        sa.CheckConstraint("source = 'collector'", name=op.f("ck_schema_snapshots_source")),
    )
    op.create_index(
        "ix_schema_snapshots_environment_history", "schema_snapshots",
        ["org_id", "project_id", "environment_id", "created_at", "id"],
    )
    op.add_column("environments", sa.Column("baseline_snapshot_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_environments_baseline_snapshot_scope", "environments", "schema_snapshots",
        ["org_id", "project_id", "id", "baseline_snapshot_id"],
        ["org_id", "project_id", "environment_id", "id"],
    )
    op.execute("""
        CREATE FUNCTION protect_schema_snapshots() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'schema snapshots are immutable'
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER schema_snapshots_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON schema_snapshots
        FOR EACH STATEMENT EXECUTE FUNCTION protect_schema_snapshots()
    """)


def downgrade() -> None:
    op.drop_constraint(
        "fk_environments_baseline_snapshot_scope", "environments", type_="foreignkey",
    )
    op.drop_column("environments", "baseline_snapshot_id")
    op.drop_table("schema_snapshots")
    op.execute("DROP FUNCTION protect_schema_snapshots()")
