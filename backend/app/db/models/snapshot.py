from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.identity import CreatedAt


class SchemaSnapshot(CreatedAt, Base):
    __tablename__ = "schema_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_schema_snapshots_environment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "imported_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_schema_snapshots_importer_membership",
        ),
        UniqueConstraint("org_id", "project_id", "environment_id", "id"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        CheckConstraint("source = 'collector'", name="source"),
        Index(
            "ix_schema_snapshots_environment_history",
            "org_id", "project_id", "environment_id", "created_at", "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    imported_by: Mapped[UUID]
    source: Mapped[str] = mapped_column(String(32))
    target_key: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict] = mapped_column(JSONB, deferred=True)
