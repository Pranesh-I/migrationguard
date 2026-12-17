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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.identity import CreatedAt

MAX_MIGRATION_FILES = 32


class ApprovedFixtureRecipe(Base):
    __tablename__ = "approved_fixture_recipes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_approved_fixture_recipes_environment_scope",
        ),
        UniqueConstraint("org_id", "project_id", "environment_id", "id"),
        UniqueConstraint("org_id", "project_id", "environment_id", "recipe_key"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    recipe_key: Mapped[str] = mapped_column(String(255))


class Migration(CreatedAt, Base):
    __tablename__ = "migrations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_migrations_environment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "submitted_by"],
            ["memberships.org_id", "memberships.user_id"],
            name="fk_migrations_submitter_membership",
        ),
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id", "recipe_id"],
            [
                "approved_fixture_recipes.org_id",
                "approved_fixture_recipes.project_id",
                "approved_fixture_recipes.environment_id",
                "approved_fixture_recipes.id",
            ],
            name="fk_migrations_approved_recipe_scope",
        ),
        UniqueConstraint("org_id", "project_id", "environment_id", "id"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        CheckConstraint("source IN ('upload', 'github')", name="source"),
        CheckConstraint(f"file_count BETWEEN 1 AND {MAX_MIGRATION_FILES}", name="file_count"),
        Index(
            "ix_migrations_environment_history",
            "org_id",
            "project_id",
            "environment_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    recipe_id: Mapped[UUID | None]
    submitted_by: Mapped[UUID]
    source: Mapped[str] = mapped_column(String(32))
    sha256: Mapped[str] = mapped_column(String(64))
    file_count: Mapped[int]
    inputs_expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MigrationFile(Base):
    __tablename__ = "migration_files"
    __table_args__ = (
        CheckConstraint(f"sequence BETWEEN 1 AND {MAX_MIGRATION_FILES}", name="sequence"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        Index("ix_migration_files_unique_path", "migration_id", text("lower(path)"), unique=True),
    )

    migration_id: Mapped[UUID] = mapped_column(ForeignKey("migrations.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    path: Mapped[str] = mapped_column(String(255))
    sql_text: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
