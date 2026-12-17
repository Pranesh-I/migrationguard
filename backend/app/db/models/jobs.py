"""Durable state for analysis submission, processing, and results."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.identity import CreatedAt

_SCOPE = ("org_id", "project_id", "environment_id")


class AnalysisEvidenceSnapshot(CreatedAt, Base):
    """Pin one analysis's migration, baseline, evidence, and ruleset inputs."""

    __tablename__ = "analysis_evidence_snapshots"
    __table_args__ = (
        UniqueConstraint(*_SCOPE, "id"),
        ForeignKeyConstraint(
            [*_SCOPE, "migration_id"],
            [f"migrations.{key}" for key in (*_SCOPE, "id")],
            name="fk_analysis_evidence_migration_scope",
        ),
        ForeignKeyConstraint(
            [*_SCOPE, "baseline_id"],
            [f"schema_snapshots.{key}" for key in (*_SCOPE, "id")],
            name="fk_analysis_evidence_baseline_scope",
        ),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        CheckConstraint("fixture_sha256 ~ '^[0-9a-f]{64}$'", name="fixture_sha256"),
        CheckConstraint("jsonb_typeof(evidence) = 'object'", name="evidence_object"),
        Index("ix_analysis_evidence_migration", *_SCOPE, "migration_id"),
        Index("ix_analysis_evidence_baseline", *_SCOPE, "baseline_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    migration_id: Mapped[UUID]
    baseline_id: Mapped[UUID]
    cutoff_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[str] = mapped_column(String(64))
    fixture_sha256: Mapped[str | None] = mapped_column(String(64))
    rules_version: Mapped[str] = mapped_column(String(64))
    engine_version: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSONB, deferred=True)
    inputs_expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalysisJob(CreatedAt, Base):
    __tablename__ = "analysis_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            [*_SCOPE, "evidence_snapshot_id"],
            [f"analysis_evidence_snapshots.{key}" for key in (*_SCOPE, "id")],
            name="fk_analysis_jobs_evidence_scope",
        ),
        ForeignKeyConstraint(
            ["org_id", "requested_by"],
            ["memberships.org_id", "memberships.user_id"],
            name="fk_analysis_jobs_requester_membership",
        ),
        UniqueConstraint(*_SCOPE, "idempotency_key", name="uq_analysis_jobs_scope_idempotency"),
        CheckConstraint("input_key ~ '^[0-9a-f]{64}$'", name="input_key"),
        CheckConstraint("attempt >= 0 AND rerun_generation >= 0", name="generations"),
        CheckConstraint("jsonb_typeof(static_result) = 'object'", name="static_result_object"),
        CheckConstraint(
            "(state = 'QUEUED' AND finished_at IS NULL AND lease_expires_at IS NULL) OR "
            "(state = 'RUNNING' AND finished_at IS NULL AND lease_expires_at IS NOT NULL "
            " AND attempt > 0 AND phase IS NOT NULL) OR "
            "(state IN ('COMPLETED', 'FAILED') AND finished_at IS NOT NULL "
            " AND lease_expires_at IS NULL AND attempt > 0)",
            name="lifecycle",
        ),
        CheckConstraint(
            "(state <> 'FAILED' OR error_code IS NOT NULL) AND "
            "(state <> 'COMPLETED' OR error_code IS NULL)",
            name="terminal_error",
        ),
        Index("ix_analysis_jobs_environment_history", *_SCOPE, "created_at", "id"),
        Index("ix_analysis_jobs_evidence", *_SCOPE, "evidence_snapshot_id"),
        Index("ix_analysis_jobs_input_key", *_SCOPE, "input_key"),
        Index(
            "ix_analysis_jobs_queued",
            "updated_at",
            "id",
            postgresql_where=text("state = 'QUEUED'"),
        ),
        Index(
            "ix_analysis_jobs_expired_lease",
            "lease_expires_at",
            "id",
            postgresql_where=text("state = 'RUNNING'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    evidence_snapshot_id: Mapped[UUID]
    requested_by: Mapped[UUID]
    input_key: Mapped[str] = mapped_column(String(64))
    static_result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), deferred=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    rerun_generation: Mapped[int] = mapped_column(server_default="0")
    state: Mapped[str] = mapped_column(String(12), server_default="QUEUED")
    phase: Mapped[str | None] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(server_default="0")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalysisReport(CreatedAt, Base):
    __tablename__ = "analysis_reports"
    __table_args__ = (
        CheckConstraint("max_severity IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="severity"),
        CheckConstraint("coverage IN ('OBSERVED','UNKNOWN')", name="coverage"),
        CheckConstraint("rehearsal IN ('PASSED','FAILED','SKIPPED','ERROR')", name="rehearsal"),
        CheckConstraint("verdict IN ('PASS','REVIEW','BLOCK')", name="verdict"),
        CheckConstraint(
            "jsonb_typeof(coverage_reasons) = 'array' AND jsonb_typeof(verdict_reasons) = 'array'",
            name="reason_arrays",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    job_id: Mapped[UUID] = mapped_column(ForeignKey("analysis_jobs.id"), unique=True)
    max_severity: Mapped[str] = mapped_column(String(8))
    coverage: Mapped[str] = mapped_column(String(8))
    coverage_reasons: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    rehearsal: Mapped[str] = mapped_column(String(7))
    verdict: Mapped[str] = mapped_column(String(6))
    details_expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verdict_reasons: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class AnalysisFinding(Base):
    __tablename__ = "analysis_findings"
    __table_args__ = (
        UniqueConstraint("report_id", "position"),
        CheckConstraint("position >= 0", name="position"),
        CheckConstraint("severity IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="severity"),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="details_object"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    report_id: Mapped[UUID] = mapped_column(ForeignKey("analysis_reports.id"))
    position: Mapped[int]
    rule_id: Mapped[str] = mapped_column(String(128))
    severity: Mapped[str] = mapped_column(String(8))
    details: Mapped[dict] = mapped_column(JSONB)


class OutboxEvent(CreatedAt, Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("job_id", "kind", "sequence"),
        CheckConstraint(
            "kind IN ('ANALYSIS_QUEUED','ANALYSIS_CONTINUATION','GITHUB_PUBLICATION')",
            name="kind",
        ),
        CheckConstraint("sequence >= 0 AND dispatch_attempts >= 0", name="counters"),
        CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL) AND "
            "(sent_at IS NULL OR lease_token IS NULL)",
            name="lease",
        ),
        Index(
            "ix_outbox_events_due",
            "available_at",
            "id",
            postgresql_where=text("sent_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    job_id: Mapped[UUID] = mapped_column(ForeignKey("analysis_jobs.id"))
    kind: Mapped[str] = mapped_column(String(24))
    sequence: Mapped[int] = mapped_column(server_default="0")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    dispatch_attempts: Mapped[int] = mapped_column(server_default="0")
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunnerCredential(CreatedAt, Base):
    __tablename__ = "runner_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            [*_SCOPE],
            ["environments.org_id", "environments.project_id", "environments.id"],
            name="fk_runner_credentials_environment_scope",
        ),
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash"),
        Index("ix_runner_credentials_environment", *_SCOPE),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    org_id: Mapped[UUID]
    project_id: Mapped[UUID]
    environment_id: Mapped[UUID]
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SandboxRun(CreatedAt, Base):
    __tablename__ = "sandbox_runs"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt"),
        CheckConstraint("attempt > 0", name="attempt"),
        CheckConstraint(
            "(status = 'QUEUED' AND started_at IS NULL AND finished_at IS NULL) OR "
            "(status = 'RUNNING' AND started_at IS NOT NULL AND finished_at IS NULL) OR "
            "(status IN ('PASSED','FAILED','ERROR') AND finished_at IS NOT NULL "
            " AND (started_at IS NULL OR finished_at >= started_at) "
            " AND (status = 'ERROR' OR started_at IS NOT NULL))",
            name="lifecycle",
        ),
        CheckConstraint("jsonb_typeof(result) = 'object'", name="result_object"),
        CheckConstraint(
            "(runner_credential_id IS NULL AND lease_id IS NULL AND lease_expires_at IS NULL) OR "
            "(runner_credential_id IS NOT NULL AND lease_id IS NOT NULL "
            "AND lease_expires_at IS NOT NULL AND started_at IS NOT NULL "
            "AND started_at < lease_expires_at "
            "AND status <> 'QUEUED')",
            name="runner_lease",
        ),
        CheckConstraint(
            "result_sha256 IS NULL OR (result_sha256 ~ '^[0-9a-f]{64}$' AND result IS NOT NULL "
            "AND lease_id IS NOT NULL AND status IN ('PASSED', 'FAILED', 'ERROR'))",
            name="result_sha256",
        ),
        CheckConstraint("image_digest ~ '^sha256:[0-9a-f]{64}$'", name="image_digest"),
        Index("ix_sandbox_runs_queue", "status", "created_at", "id"),
        Index("ix_sandbox_runs_runner_lease", "runner_credential_id", "lease_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    job_id: Mapped[UUID] = mapped_column(ForeignKey("analysis_jobs.id"))
    attempt: Mapped[int]
    status: Mapped[str] = mapped_column(String(7), server_default="QUEUED")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    runner_credential_id: Mapped[UUID | None] = mapped_column(ForeignKey("runner_credentials.id"))
    lease_id: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result_sha256: Mapped[str | None] = mapped_column(String(64))
    image_digest: Mapped[str | None] = mapped_column(String(71))
