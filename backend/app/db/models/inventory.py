from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.identity import CreatedAt


class InventoryResource(CreatedAt):
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Project(InventoryResource, Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "slug"),
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="slug"),
    )

    org_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    slug: Mapped[str] = mapped_column(String(63))


class Environment(InventoryResource, Base):
    __tablename__ = "environments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id"], ["projects.org_id", "projects.id"],
            name="fk_environments_project_scope",
        ),
        UniqueConstraint("org_id", "project_id", "id"),
        UniqueConstraint("org_id", "project_id", "name"),
        ForeignKeyConstraint(
            ["org_id", "project_id", "id", "baseline_snapshot_id"],
            ["schema_snapshots.org_id", "schema_snapshots.project_id",
             "schema_snapshots.environment_id", "schema_snapshots.id"],
            name="fk_environments_baseline_snapshot_scope", use_alter=True,
        ),
    )

    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(128))
    target_key: Mapped[str] = mapped_column(String(255))
    allowed_schemas: Mapped[list[str]] = mapped_column(ARRAY(Text()))
    baseline_snapshot_id: Mapped[UUID | None]


class Service(InventoryResource, Base):
    __tablename__ = "services"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id"], ["projects.org_id", "projects.id"],
            name="fk_services_project_scope",
        ),
        UniqueConstraint("org_id", "project_id", "id"),
        UniqueConstraint("org_id", "project_id", "slug"),
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="slug"),
    )

    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    slug: Mapped[str] = mapped_column(String(63))
    repository_url: Mapped[str | None] = mapped_column(Text)


class Deployment(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_deployments_environment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "project_id", "service_id"],
            ["services.org_id", "services.project_id", "services.id"],
            name="fk_deployments_service_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "asserted_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_deployments_asserted_by_membership",
        ),
        CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name="time_order"),
        Index(
            "ix_deployments_environment_history",
            "org_id", "project_id", "environment_id", "started_at", "id",
        ),
        Index("ix_deployments_service_scope", "org_id", "project_id", "service_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    service_id: Mapped[UUID]
    version: Mapped[str] = mapped_column(String(255))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    asserted_by: Mapped[UUID]


class ServiceToken(CreatedAt, Base):
    __tablename__ = "service_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_service_tokens_environment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "project_id", "service_id"],
            ["services.org_id", "services.project_id", "services.id"],
            name="fk_service_tokens_service_scope",
        ),
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash"),
        UniqueConstraint("org_id", "id"),
        Index("ix_service_tokens_environment_scope", "org_id", "project_id", "environment_id"),
        Index("ix_service_tokens_service_scope", "org_id", "project_id", "service_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    service_id: Mapped[UUID]
    target_key: Mapped[str] = mapped_column(String(255))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
