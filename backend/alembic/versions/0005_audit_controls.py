"""Correlate audit events with requests and restrict deletion to the table owner."""

import sqlalchemy as sa
from alembic import op

revision = "0005_audit_controls"
down_revision = "0004_inventory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_events", sa.Column("request_id", sa.Uuid(), nullable=True))
    op.create_index("ix_audit_events_created_at_id", "audit_events", ["created_at", "id"])
    op.create_index("ix_audit_events_request_id", "audit_events", ["request_id"])
    op.execute("""
        CREATE FUNCTION restrict_audit_removal() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT pg_catalog.pg_has_role(
                (SELECT relowner FROM pg_catalog.pg_class WHERE oid = TG_RELID), 'USAGE'
            ) THEN
                RAISE EXCEPTION 'audit retention requires the table owner role'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER audit_events_owner_only_removal
        BEFORE DELETE OR TRUNCATE ON audit_events
        FOR EACH STATEMENT EXECUTE FUNCTION restrict_audit_removal()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER audit_events_owner_only_removal ON audit_events")
    op.execute("DROP FUNCTION restrict_audit_removal()")
    op.drop_index("ix_audit_events_request_id", table_name="audit_events")
    op.drop_index("ix_audit_events_created_at_id", table_name="audit_events")
    op.drop_column("audit_events", "request_id")
