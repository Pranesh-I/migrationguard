"""Create organization-scoped inventory and deployment history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_inventory"
down_revision = "0003_membership"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()"))


def _timestamp(name: str, *, optional: bool = False) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=optional,
        server_default=None if optional else sa.text("now()"),
    )


def _scope_columns(*names: str) -> list[sa.Column]:
    return [sa.Column(name, sa.Uuid(), nullable=False) for name in names]


def upgrade() -> None:
    op.create_table(
        "projects",
        _id(),
        *_scope_columns("org_id"),
        sa.Column("slug", sa.String(63), nullable=False),
        _timestamp("created_at"),
        _timestamp("archived_at", optional=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
        sa.ForeignKeyConstraint(
            ["org_id"], ["organizations.id"], name=op.f("fk_projects_org_id_organizations")
        ),
        sa.UniqueConstraint("org_id", "id", name=op.f("uq_projects_org_id_id")),
        sa.UniqueConstraint("org_id", "slug", name=op.f("uq_projects_org_id_slug")),
        sa.CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name=op.f("ck_projects_slug")),
    )
    op.create_table(
        "environments",
        _id(),
        *_scope_columns("org_id", "project_id"),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("target_key", sa.String(255), nullable=False),
        sa.Column("allowed_schemas", postgresql.ARRAY(sa.Text()), nullable=False),
        _timestamp("created_at"),
        _timestamp("archived_at", optional=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_environments")),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id"], ["projects.org_id", "projects.id"],
            name="fk_environments_project_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "project_id", "id", name=op.f("uq_environments_org_id_project_id_id")
        ),
        sa.UniqueConstraint(
            "org_id", "project_id", "name", name=op.f("uq_environments_org_id_project_id_name")
        ),
    )
    op.create_table(
        "services",
        _id(),
        *_scope_columns("org_id", "project_id"),
        sa.Column("slug", sa.String(63), nullable=False),
        sa.Column("repository_url", sa.Text(), nullable=True),
        _timestamp("created_at"),
        _timestamp("archived_at", optional=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_services")),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id"], ["projects.org_id", "projects.id"],
            name="fk_services_project_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "project_id", "id", name=op.f("uq_services_org_id_project_id_id")
        ),
        sa.UniqueConstraint(
            "org_id", "project_id", "slug", name=op.f("uq_services_org_id_project_id_slug")
        ),
        sa.CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name=op.f("ck_services_slug")),
    )
    op.create_table(
        "deployments",
        _id(),
        *_scope_columns("org_id", "project_id", "environment_id", "service_id", "asserted_by"),
        sa.Column("version", sa.String(255), nullable=False),
        _timestamp("started_at"),
        _timestamp("ended_at", optional=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deployments")),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_deployments_environment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "service_id"],
            ["services.org_id", "services.project_id", "services.id"],
            name="fk_deployments_service_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "asserted_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_deployments_asserted_by_membership",
        ),
        sa.CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at", name=op.f("ck_deployments_time_order")
        ),
    )
    op.create_index(
        "ix_deployments_environment_history", "deployments",
        ["org_id", "project_id", "environment_id", "started_at", "id"],
    )
    op.create_index(
        "ix_deployments_service_scope", "deployments", ["org_id", "project_id", "service_id"]
    )
    op.create_table(
        "service_tokens",
        _id(),
        *_scope_columns("org_id", "project_id", "environment_id", "service_id"),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _timestamp("created_at"),
        _timestamp("revoked_at", optional=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_tokens")),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_service_tokens_environment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "project_id", "service_id"],
            ["services.org_id", "services.project_id", "services.id"],
            name="fk_service_tokens_service_scope",
        ),
        sa.UniqueConstraint("token_hash", name=op.f("uq_service_tokens_token_hash")),
        sa.CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_service_tokens_token_hash")
        ),
    )
    op.create_index(
        "ix_service_tokens_environment_scope",
        "service_tokens",
        ["org_id", "project_id", "environment_id"],
    )
    op.create_index(
        "ix_service_tokens_service_scope", "service_tokens", ["org_id", "project_id", "service_id"]
    )


def downgrade() -> None:
    op.drop_table("service_tokens")
    op.drop_table("deployments")
    op.drop_table("services")
    op.drop_table("environments")
    op.drop_table("projects")
