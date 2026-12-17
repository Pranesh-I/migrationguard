"""Allow owner-only one-way input expiry while retaining identity and hashes."""

import sqlalchemy as sa
from alembic import op

revision = "0017_retention_markers"
down_revision = "0016_github_check_outbox"
branch_labels = None
depends_on = None


def upgrade():
    for table, column in (
        ("migrations", "inputs_expired_at"),
        ("analysis_evidence_snapshots", "inputs_expired_at"),
        ("analysis_reports", "details_expired_at"),
    ):
        op.add_column(table, sa.Column(column, sa.DateTime(timezone=True), nullable=True))
    op.execute("""
    CREATE FUNCTION allow_retention_expiry() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NOT pg_catalog.pg_has_role(
        (SELECT relowner FROM pg_catalog.pg_class WHERE oid=TG_RELID), 'USAGE')
        OR current_setting('migrationguard.retention', true) IS DISTINCT FROM 'on'
      THEN RAISE EXCEPTION 'inputs are immutable; expiry requires the owner retention operation'
        USING ERRCODE='insufficient_privilege'; END IF;
      IF TG_TABLE_NAME='migration_files' THEN
        IF NEW.sql_text='' AND OLD.sql_text<>''
          AND (to_jsonb(NEW)-'sql_text')=(to_jsonb(OLD)-'sql_text')
          AND EXISTS (SELECT 1 FROM public.migrations WHERE id=OLD.migration_id
                      AND inputs_expired_at IS NOT NULL)
        THEN RETURN NEW; END IF;
      ELSIF OLD.inputs_expired_at IS NULL AND NEW.inputs_expired_at IS NOT NULL THEN
        IF TG_TABLE_NAME='migrations' AND
          (to_jsonb(NEW)-'inputs_expired_at')=(to_jsonb(OLD)-'inputs_expired_at')
        THEN RETURN NEW;
        ELSIF TG_TABLE_NAME='analysis_evidence_snapshots' AND NEW.evidence='{}'::jsonb
          AND (to_jsonb(NEW)-'inputs_expired_at'-'evidence')=
              (to_jsonb(OLD)-'inputs_expired_at'-'evidence')
        THEN RETURN NEW; END IF;
      END IF;
      RAISE EXCEPTION 'retention may only expire content once, preserving identity and hashes'
        USING ERRCODE='insufficient_privilege';
    END; $$
    """)
    for table, trigger, guard in (
        ("migrations", "migrations_immutable", "protect_migration_bundle"),
        ("migration_files", "migration_files_immutable", "protect_migration_bundle"),
        ("analysis_evidence_snapshots", "analysis_evidence_immutable", "protect_analysis_evidence"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE DELETE OR TRUNCATE ON {table} "
            f"FOR EACH STATEMENT EXECUTE FUNCTION {guard}()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_retention_update BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION allow_retention_expiry()"
        )


def downgrade():
    for table, trigger, guard in (
        ("migrations", "migrations_immutable", "protect_migration_bundle"),
        ("migration_files", "migration_files_immutable", "protect_migration_bundle"),
        ("analysis_evidence_snapshots", "analysis_evidence_immutable", "protect_analysis_evidence"),
    ):
        op.execute(f"DROP TRIGGER {table}_retention_update ON {table}")
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} "
            f"FOR EACH STATEMENT EXECUTE FUNCTION {guard}()"
        )
    op.execute("DROP FUNCTION allow_retention_expiry()")
    for table, column in (
        ("analysis_reports", "details_expired_at"),
        ("analysis_evidence_snapshots", "inputs_expired_at"),
        ("migrations", "inputs_expired_at"),
    ):
        op.drop_column(table, column)
