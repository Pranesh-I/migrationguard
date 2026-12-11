"""Database-clock leases and fenced transitions for analysis jobs."""

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import AnalysisJob, OutboxEvent

MAX_JOB_ATTEMPTS = 4
LEASE_DURATION = timedelta(seconds=90)
RETRY_DELAYS = (5, 15, 45)


class Phase(StrEnum):
    PREPARE = "prepare"
    PARSE = "parse"
    EVIDENCE = "evidence"
    REHEARSAL = "rehearsal"
    REPORT_READY = "report_ready"


@dataclass(frozen=True, slots=True)
class Lease:
    job_id: UUID
    attempt: int
    phase: Phase


def enqueue_analysis(db: Session, job_id: UUID, delay: timedelta = timedelta()) -> None:
    """Append an outbox event while the caller holds the job row lock."""
    sequence = db.scalar(select(func.coalesce(func.max(OutboxEvent.sequence), -1)).where(
        OutboxEvent.job_id == job_id, OutboxEvent.kind == "ANALYSIS_QUEUED",
    ))
    db.add(OutboxEvent(
        job_id=job_id, kind="ANALYSIS_QUEUED", sequence=sequence + 1,
        available_at=func.clock_timestamp() + delay,
    ))


def claim_job(db: Session, job_id: UUID, phases: tuple[Phase, ...]) -> Lease | None:
    """Claim only available work in a phase the worker knows how to execute."""
    # Read the latest outbox deadline only after acquiring the job lock.
    if db.scalar(select(AnalysisJob.id).where(
        AnalysisJob.id == job_id, AnalysisJob.state == "QUEUED",
    ).with_for_update()) is None:
        return None
    now = func.clock_timestamp()
    phase = func.coalesce(AnalysisJob.phase, Phase.PREPARE.value)
    ready_at = (
        select(OutboxEvent.available_at)
        .where(OutboxEvent.job_id == job_id, OutboxEvent.kind == "ANALYSIS_QUEUED")
        .order_by(OutboxEvent.sequence.desc())
        .limit(1)
        .scalar_subquery()
    )
    row = db.execute(
        update(AnalysisJob)
        .where(
            AnalysisJob.id == job_id, AnalysisJob.state == "QUEUED",
            AnalysisJob.attempt < MAX_JOB_ATTEMPTS, phase.in_(phases),
            func.coalesce(ready_at <= now, True),
        )
        .values(
            state="RUNNING", phase=phase, attempt=AnalysisJob.attempt + 1,
            heartbeat_at=now, lease_expires_at=now + LEASE_DURATION, updated_at=now,
        )
        .returning(AnalysisJob.attempt, AnalysisJob.phase)
    ).one_or_none()
    return Lease(job_id, row.attempt, Phase(row.phase)) if row is not None else None


def _update_owned(db: Session, lease: Lease, **values) -> bool:
    # Lock before evaluating the deadline so time spent waiting for ownership counts.
    row = db.scalar(select(AnalysisJob.id).where(
        AnalysisJob.id == lease.job_id, AnalysisJob.state == "RUNNING",
        AnalysisJob.attempt == lease.attempt, AnalysisJob.phase == lease.phase,
    ).with_for_update())
    if row is None:
        return False
    return db.scalar(
        update(AnalysisJob)
        .where(AnalysisJob.id == row, AnalysisJob.lease_expires_at > func.clock_timestamp())
        .values(updated_at=func.clock_timestamp(), **values)
        .returning(AnalysisJob.id)
    ) is not None


def heartbeat(db: Session, lease: Lease) -> bool:
    now = func.clock_timestamp()
    return _update_owned(db, lease, heartbeat_at=now, lease_expires_at=now + LEASE_DURATION)


def checkpoint(db: Session, lease: Lease, phase: Phase) -> Lease | None:
    """Persist the next phase under the same attempt and refresh the lease."""
    now = func.clock_timestamp()
    if not _update_owned(db, lease, phase=phase, heartbeat_at=now,
                         lease_expires_at=now + LEASE_DURATION):
        return None
    return Lease(lease.job_id, lease.attempt, phase)


def finish_attempt(db: Session, lease: Lease, *, error_code: str | None = None) -> bool:
    """Fence terminal writes. The caller can persist results in this same transaction."""
    return _update_owned(
        db, lease, state="COMPLETED" if error_code is None else "FAILED", error_code=error_code,
        finished_at=func.clock_timestamp(), lease_expires_at=None, heartbeat_at=None,
    )


def retry_attempt(
    db: Session, lease: Lease, *, error_code: str, resume_phase: Phase | None = None,
) -> bool:
    """Release ownership and queue the same phase after a bounded delay."""
    if lease.attempt >= MAX_JOB_ATTEMPTS:
        return finish_attempt(db, lease, error_code=error_code)
    if not _update_owned(
        db, lease, state="QUEUED", phase=resume_phase or lease.phase, error_code=error_code,
        lease_expires_at=None, heartbeat_at=None,
    ):
        return False
    enqueue_analysis(db, lease.job_id, timedelta(seconds=RETRY_DELAYS[lease.attempt - 1]))
    return True


def stage_static_result(
    db: Session, lease: Lease, result: dict, *, phase: Phase = Phase.REPORT_READY,
) -> Lease | None:
    """Checkpoint the interim result while retaining the current attempt."""
    now = func.clock_timestamp()
    if not _update_owned(
        db, lease, phase=phase, static_result=result,
        heartbeat_at=now, lease_expires_at=now + LEASE_DURATION,
    ):
        return None
    return Lease(lease.job_id, lease.attempt, phase)
