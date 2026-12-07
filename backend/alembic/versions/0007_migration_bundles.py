"""Create immutable, ordered SQL migration bundles and scoped recipe approvals."""

import sqlalchemy as sa
from alembic import op

revision = "0007_migration_bundles"
down_revision = "0006_schema_snapshots"
branch_labels = None
depends_on = None

SCOPE = ["org_id", "project_id", "environment_id"]


def _uuid_columns(*names):
    return [sa.Column(name, sa.Uuid(), nullable=False) for name in names]


def _id():
    return sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()"))


def _environment_scope(table):
    return sa.ForeignKeyConstraint(
        SCOPE, ["environments.org_id", "environments.project_id", "environments.id"],
        name=f"fk_{table}_environment_scope",
    )


def upgrade() -> None:
    op.create_table(
        "approved_fixture_recipes", _id(), *_uuid_columns(*SCOPE),
        sa.Column("recipe_key", sa.String(255), nullable=False),
        _environment_scope("approved_fixture_recipes"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(*SCOPE, "id"),
        sa.UniqueConstraint(*SCOPE, "recipe_key"),
    )
    op.create_table(
        "migrations", _id(), *_uuid_columns(*SCOPE, "submitted_by"),
        sa.Column("recipe_id", sa.Uuid()),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("file_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        _environment_scope("migrations"),
        sa.ForeignKeyConstraint(
            ["org_id", "submitted_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_migrations_submitter_membership",
        ),
        sa.ForeignKeyConstraint(
            [*SCOPE, "recipe_id"], [f"approved_fixture_recipes.{key}" for key in [*SCOPE, "id"]],
            name="fk_migrations_approved_recipe_scope",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        sa.CheckConstraint("source = 'upload'", name="source"),
        sa.CheckConstraint("file_count BETWEEN 1 AND 32", name="file_count"),
    )
    op.create_index("ix_migrations_environment_history", "migrations", [*SCOPE, "created_at", "id"])
    op.create_table(
        "migration_files", *_uuid_columns("migration_id"),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(255), nullable=False),
        sa.Column("sql_text", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("migration_id", "sequence"),
        sa.ForeignKeyConstraint(["migration_id"], ["migrations.id"]),
        sa.CheckConstraint("sequence BETWEEN 1 AND 32", name="sequence"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    )
    op.create_index("ix_migration_files_unique_path", "migration_files",
                    ["migration_id", sa.text("lower(path)")], unique=True)
    op.execute("""
        CREATE FUNCTION protect_migration_bundle() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'migration bundles are immutable'
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
    """)
    op.execute("""
        CREATE FUNCTION check_migration_bundle() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            bundle_id uuid;
        BEGIN
            IF TG_TABLE_NAME = 'migrations' THEN bundle_id := NEW.id;
            ELSE bundle_id := NEW.migration_id;
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM public.migrations AS m JOIN public.migration_files AS f
                ON f.migration_id = m.id WHERE m.id = bundle_id GROUP BY m.file_count
                HAVING count(*) = m.file_count AND max(f.sequence) = m.file_count
            ) THEN
                RAISE EXCEPTION 'migration bundle must have a complete, fixed file sequence'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    for table in ("migrations", "migration_files"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION protect_migration_bundle()
        """)
        op.execute(f"""
            CREATE CONSTRAINT TRIGGER {table}_complete AFTER INSERT ON {table}
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_migration_bundle()
        """)
    op.execute("""
        CREATE FUNCTION manage_fixture_recipe_approvals() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT pg_catalog.pg_has_role(
                (SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID), 'USAGE'
            ) THEN
                RAISE EXCEPTION 'fixture recipe approval requires the table owner'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'fixture recipe approvals are immutable'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER approved_fixture_recipes_owner_only
        BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON approved_fixture_recipes
        FOR EACH STATEMENT EXECUTE FUNCTION manage_fixture_recipe_approvals()
    """)


def downgrade() -> None:
    op.drop_table("migration_files")
    op.drop_table("migrations")
    op.drop_table("approved_fixture_recipes")
    op.execute("DROP FUNCTION check_migration_bundle()")
    op.execute("DROP FUNCTION protect_migration_bundle()")
    op.execute("DROP FUNCTION manage_fixture_recipe_approvals()")
