from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.identity import CreatedAt


class TelemetryBatch(CreatedAt, Base):
    """A stable retry UUID is unique within a token's lifetime, including rotation."""

    __tablename__ = "telemetry_batches"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "token_id"], ["service_tokens.org_id", "service_tokens.id"],
        ),
        Index("ix_telemetry_batches_retention", "created_at"),
    )

    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    token_id: Mapped[UUID] = mapped_column(primary_key=True)
    batch_id: Mapped[UUID] = mapped_column(primary_key=True)


def _scope_constraints(table: str) -> tuple[ForeignKeyConstraint, ForeignKeyConstraint]:
    return (
        ForeignKeyConstraint(
            ["org_id", "project_id", "environment_id"],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name=f"fk_{table}_environment_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "project_id", "service_id"],
            ["services.org_id", "services.project_id", "services.id"],
            name=f"fk_{table}_service_scope",
        ),
    )


class DailyBucket:
    org_id: Mapped[UUID] = mapped_column(primary_key=True)
    project_id: Mapped[UUID] = mapped_column(primary_key=True)
    environment_id: Mapped[UUID] = mapped_column(primary_key=True)
    service_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(255), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    # The adapter can report a stale manifest. Preserve its hash as evidence of that gap.
    snapshot_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)


class ObservationBucket(DailyBucket, Base):
    __tablename__ = "observation_buckets"
    __table_args__ = (
        *_scope_constraints(__tablename__),
        PrimaryKeyConstraint(
            "org_id", "project_id", "environment_id", "service_id", "version", "day",
            "snapshot_sha256", "schema_name", "table_name", "column_name", "operation", "kind",
        ),
        CheckConstraint("snapshot_sha256 ~ '^[0-9a-f]{64}$'", name="snapshot_sha256"),
        CheckConstraint("operation IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')", name="operation"),
        CheckConstraint(
            "(kind = 'column' AND column_name <> '') OR "
            "(kind IN ('relation', 'row_shape', 'positional_insert') AND column_name = '')",
            name="object_kind",
        ),
        CheckConstraint("count > 0", name="positive_count"),
        CheckConstraint(
            "first_observed_at <= last_observed_at AND "
            "(first_observed_at AT TIME ZONE 'UTC')::date = day AND "
            "(last_observed_at AT TIME ZONE 'UTC')::date = day",
            name="observation_day",
        ),
        Index("ix_observation_buckets_retention", "day"),
    )

    schema_name: Mapped[str] = mapped_column(String(63), primary_key=True)
    table_name: Mapped[str] = mapped_column(String(63), primary_key=True)
    # An empty column name identifies relation-level evidence.
    column_name: Mapped[str] = mapped_column(String(63), primary_key=True)
    operation: Mapped[str] = mapped_column(String(6), primary_key=True)
    kind: Mapped[str] = mapped_column(String(17), primary_key=True)
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    count: Mapped[int] = mapped_column(BigInteger)


class CoverageBucket(DailyBucket, Base):
    __tablename__ = "coverage_buckets"
    __table_args__ = (
        *_scope_constraints(__tablename__),
        CheckConstraint("snapshot_sha256 ~ '^[0-9a-f]{64}$'", name="snapshot_sha256"),
        CheckConstraint(
            "seen >= 0 AND unresolved BETWEEN 0 AND seen AND dropped >= 0", name="counts",
        ),
        CheckConstraint(
            "(last_heartbeat_at AT TIME ZONE 'UTC')::date = day", name="heartbeat_day",
        ),
        Index("ix_coverage_buckets_retention", "day"),
    )

    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen: Mapped[int] = mapped_column(BigInteger, server_default="0")
    unresolved: Mapped[int] = mapped_column(BigInteger, server_default="0")
    dropped: Mapped[int] = mapped_column(BigInteger, server_default="0")


class DeclaredDependency(CreatedAt, Base):
    __tablename__ = "declared_dependencies"
    __table_args__ = (
        *_scope_constraints(__tablename__),
        ForeignKeyConstraint(
            ["org_id", "declared_by"], ["memberships.org_id", "memberships.user_id"],
            name="fk_declared_dependencies_declarer",
        ),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        Index("ix_declared_dependencies_retention", "expires_at"),
        Index(
            "ix_declared_dependencies_scope", "org_id", "project_id", "environment_id",
            "service_id", "version",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    service_id: Mapped[UUID]
    version: Mapped[str] = mapped_column(String(255))
    schema_name: Mapped[str] = mapped_column(String(63))
    table_name: Mapped[str] = mapped_column(String(63))
    column_name: Mapped[str | None] = mapped_column(String(63))
    declared_by: Mapped[UUID]
    provenance: Mapped[str] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
