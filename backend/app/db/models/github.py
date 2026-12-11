from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.identity import CreatedAt


class GitHubBinding(CreatedAt, Base):
    __tablename__ = "github_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_github_bindings_environment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id", "baseline_snapshot_id"],
            ["schema_snapshots.org_id", "schema_snapshots.project_id",
             "schema_snapshots.environment_id", "schema_snapshots.id"],
            name="fk_github_bindings_baseline_scope",
        ),
        UniqueConstraint(
            "installation_id", "repository_id", "base_branch",
            name="uq_github_bindings_repository_branch",
        ),
        CheckConstraint("installation_id > 0 AND repository_id > 0", name="positive_github_ids"),
    )

    environment_id: Mapped[UUID] = mapped_column(primary_key=True)
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    installation_id: Mapped[int] = mapped_column(BigInteger)
    repository_id: Mapped[int] = mapped_column(BigInteger)
    base_branch: Mapped[str] = mapped_column(String(255))
    sql_directory: Mapped[str] = mapped_column(String(255))
    baseline_snapshot_id: Mapped[UUID]


class GitHubDelivery(CreatedAt, Base):
    __tablename__ = "github_deliveries"
    __table_args__ = (
        CheckConstraint(
            "installation_id > 0 AND repository_id > 0", name="positive_github_ids",
        ),
        CheckConstraint("body_sha256 ~ '^[a-f0-9]{64}$'", name="body_sha256"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    body_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    installation_id: Mapped[int] = mapped_column(BigInteger)
    repository_id: Mapped[int] = mapped_column(BigInteger)
    event: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(32))
    context: Mapped[dict] = mapped_column(JSONB)


class GitHubDeliveryOutbox(CreatedAt, Base):
    __tablename__ = "github_delivery_outbox"
    __table_args__ = (
        Index(
            "ix_github_delivery_outbox_pending", "created_at", "delivery_id",
            postgresql_where=text("processed_at IS NULL"),
        ),
    )

    delivery_id: Mapped[UUID] = mapped_column(ForeignKey("github_deliveries.id"), primary_key=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
