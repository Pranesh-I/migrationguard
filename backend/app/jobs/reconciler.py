"""Recover stale queued jobs and expired worker leases in bounded batches."""

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import AnalysisJob, OutboxEvent
from app.db.session import Database
from app.jobs.dispatcher import ANALYSIS_EVENT_KINDS, DEFAULT_BATCH_SIZE

QUEUED_STALE_AFTER = timedelta(minutes=3)
MAX_JOB_ATTEMPTS = 4

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReconcileCounts:
    republished: int = 0
    requeued: int = 0
    failed: int = 0


def _enqueue(db: Session, job: AnalysisJob) -> None:
    # Reconciliation holds the job row lock while allocating the next sequence.
    sequence = db.scalar(select(func.coalesce(func.max(OutboxEvent.sequence), -1)).where(
        OutboxEvent.job_id == job.id, OutboxEvent.kind == "ANALYSIS_QUEUED",
    ))
    db.add(OutboxEvent(job_id=job.id, kind="ANALYSIS_QUEUED", sequence=sequence + 1))


def reconcile_once(
    database: Database, *, batch_size: int = DEFAULT_BATCH_SIZE,
) -> ReconcileCounts:
    with database.session() as db:
        now = db.scalar(select(func.statement_timestamp()))
        cutoff = now - QUEUED_STALE_AFTER
        recent_or_pending = select(OutboxEvent.id).where(
            OutboxEvent.job_id == AnalysisJob.id, OutboxEvent.kind.in_(ANALYSIS_EVENT_KINDS),
            or_(OutboxEvent.sent_at.is_(None), OutboxEvent.sent_at > cutoff),
        ).exists()
        stale = db.scalars(
            select(AnalysisJob)
            .where(
                AnalysisJob.state == "QUEUED", AnalysisJob.updated_at <= cutoff,
                ~recent_or_pending,
            )
            .order_by(AnalysisJob.updated_at, AnalysisJob.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True, of=AnalysisJob)
        ).all()
        expired = db.scalars(
            select(AnalysisJob)
            .where(AnalysisJob.state == "RUNNING", AnalysisJob.lease_expires_at <= now)
            .order_by(AnalysisJob.lease_expires_at, AnalysisJob.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True, of=AnalysisJob)
        ).all()

        for job in stale:
            _enqueue(db, job)
            job.updated_at = now
        requeued = failed = 0
        for job in expired:
            job.lease_expires_at = None
            job.heartbeat_at = None
            job.updated_at = now
            if job.attempt >= MAX_JOB_ATTEMPTS:
                job.state = "FAILED"
                job.error_code = "attempts_exhausted"
                job.finished_at = now
                failed += 1
            else:
                job.state = "QUEUED"
                job.error_code = "lease_expired"
                _enqueue(db, job)
                requeued += 1
    counts = ReconcileCounts(len(stale), requeued, failed)
    if counts.republished or counts.requeued or counts.failed:
        logger.info(
            "analysis_reconcile republished=%d requeued=%d failed=%d",
            counts.republished, counts.requeued, counts.failed,
        )
    return counts
