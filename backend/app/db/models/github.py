from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKeyConstraint, String, UniqueConstraint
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
