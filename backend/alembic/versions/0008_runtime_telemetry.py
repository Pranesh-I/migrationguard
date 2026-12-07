"""Add runtime telemetry storage and bind credentials to their configured target."""

import sqlalchemy as sa
from alembic import op

revision = "0008_runtime_telemetry"
down_revision = "0007_migration_bundles"
branch_labels = None
depends_on = None

SCOPE = ("org_id", "project_id", "environment_id", "service_id")
BUCKET_KEY = (*SCOPE, "version", "day", "snapshot_sha256")


def _uuid_columns(*names):
    return [sa.Column(name, sa.Uuid(), nullable=False) for name in names]


def _scope_constraints(table):
    return (
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name=f"fk_{table}_environment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "service_id"],
            ["services.org_id", "services.project_id", "services.id"],
            name=f"fk_{table}_service_scope",
        ),
    )


def _bucket_columns():
    return (
        *_uuid_columns(*SCOPE),
        sa.Column("version", sa.String(255), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("snapshot_sha256", sa.String(64), nullable=False),
        sa.CheckConstraint("snapshot_sha256 ~ '^[0-9a-f]{64}$'", name="snapshot_sha256"),
    )


def _created_at():
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(),
    )


def upgrade() -> None:
    op.add_column("service_tokens", sa.Column("target_key", sa.String(255)))
    op.execute("""
        UPDATE service_tokens AS token SET target_key = env.target_key
        FROM environments AS env
        WHERE (token.org_id, token.project_id, token.environment_id) =
              (env.org_id, env.project_id, env.id)
    """)
    op.alter_column("service_tokens", "target_key", nullable=False)
    op.create_unique_constraint(
        op.f("uq_service_tokens_org_id_id"), "service_tokens", ["org_id", "id"],
    )
    op.create_table(
        "telemetry_batches", *_uuid_columns("org_id", "token_id", "batch_id"), _created_at(),
        sa.ForeignKeyConstraint(
            ["org_id", "token_id"], ["service_tokens.org_id", "service_tokens.id"],
        ),
        sa.PrimaryKeyConstraint("org_id", "token_id", "batch_id"),
    )
    op.create_index("ix_telemetry_batches_retention", "telemetry_batches", ["created_at"])
    op.create_table(
        "observation_buckets", *_bucket_columns(), *_scope_constraints("observation_buckets"),
        sa.Column("schema_name", sa.String(63), nullable=False),
        sa.Column("table_name", sa.String(63), nullable=False),
        sa.Column("column_name", sa.String(63), nullable=False),
        sa.Column("operation", sa.String(6), nullable=False),
        sa.Column("kind", sa.String(17), nullable=False),
        sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint(
            *BUCKET_KEY, "schema_name", "table_name", "column_name", "operation", "kind",
        ),
        sa.CheckConstraint(
            "operation IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')", name="operation",
        ),
        sa.CheckConstraint(
            "(kind = 'column' AND column_name <> '') OR "
            "(kind IN ('relation', 'row_shape', 'positional_insert') AND column_name = '')",
            name="object_kind",
        ),
        sa.CheckConstraint("count > 0", name="positive_count"),
        sa.CheckConstraint(
            "first_observed_at <= last_observed_at AND "
            "(first_observed_at AT TIME ZONE 'UTC')::date = day AND "
            "(last_observed_at AT TIME ZONE 'UTC')::date = day",
            name="observation_day",
        ),
    )
    op.create_index("ix_observation_buckets_retention", "observation_buckets", ["day"])
    op.create_table(
        "coverage_buckets", *_bucket_columns(), *_scope_constraints("coverage_buckets"),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("seen", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("unresolved", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("dropped", sa.BigInteger(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint(*BUCKET_KEY),
        sa.CheckConstraint(
            "seen >= 0 AND unresolved BETWEEN 0 AND seen AND dropped >= 0", name="counts",
        ),
        sa.CheckConstraint(
            "(last_heartbeat_at AT TIME ZONE 'UTC')::date = day", name="heartbeat_day",
        ),
    )
    op.create_index("ix_coverage_buckets_retention", "coverage_buckets", ["day"])
    op.create_table(
        "declared_dependencies", *_uuid_columns(*SCOPE, "declared_by"), _created_at(),
        *_scope_constraints("declared_dependencies"),
        sa.Column("id", sa.Uuid(), server_default=sa.func.gen_random_uuid(), nullable=False),
        sa.Column("version", sa.String(255), nullable=False),
        sa.Column("schema_name", sa.String(63), nullable=False),
        sa.Column("table_name", sa.String(63), nullable=False),
        sa.Column("column_name", sa.String(63)),
        sa.Column("provenance", sa.String(255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["org_id", "declared_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_declared_dependencies_declarer",
        ),
        sa.CheckConstraint("expires_at > created_at", name="expires_after_creation"),
    )
    op.create_index("ix_declared_dependencies_retention", "declared_dependencies", ["expires_at"])
    op.create_index(
        "ix_declared_dependencies_scope", "declared_dependencies", [*SCOPE, "version"],
    )


def downgrade() -> None:
    op.drop_table("declared_dependencies")
    op.drop_table("coverage_buckets")
    op.drop_table("observation_buckets")
    op.drop_table("telemetry_batches")
    op.drop_constraint(op.f("uq_service_tokens_org_id_id"), "service_tokens", type_="unique")
    op.drop_column("service_tokens", "target_key")
