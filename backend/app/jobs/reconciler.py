"""Recover stale queued jobs and expired worker leases in bounded batches."""

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, or_, select

from app.db.models import AnalysisJob, OutboxEvent, SandboxRun
from app.db.session import Database
from app.jobs.dispatcher import ANALYSIS_EVENT_KINDS, DEFAULT_BATCH_SIZE
from app.jobs.leases import MAX_JOB_ATTEMPTS, RETRY_DELAYS, Phase, enqueue_analysis

QUEUED_STALE_AFTER = timedelta(minutes=3)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReconcileCounts:
    republished: int = 0
    requeued: int = 0
    failed: int = 0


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
            enqueue_analysis(db, job.id)
            job.updated_at = now
        requeued = failed = 0
        for job in expired:
            rehearsal = job.phase == Phase.REHEARSAL
            if rehearsal:
                run = db.scalar(select(SandboxRun).where(
                    SandboxRun.job_id == job.id, SandboxRun.attempt == job.attempt,
                    SandboxRun.status.in_(("QUEUED", "RUNNING")),
                ).with_for_update())
                if run is not None:
                    run.status, run.finished_at = "ERROR", now
                    run.result = {"error_code": "sandbox_lease_expired"}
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
                delay = timedelta()
                if rehearsal:
                    job.phase = Phase.EVIDENCE
                    delay = timedelta(seconds=RETRY_DELAYS[job.attempt - 1])
                enqueue_analysis(db, job.id, delay)
                requeued += 1
    counts = ReconcileCounts(len(stale), requeued, failed)
    if counts.republished or counts.requeued or counts.failed:
        logger.info(
            "analysis_reconcile republished=%d requeued=%d failed=%d",
            counts.republished, counts.requeued, counts.failed,
        )
    return counts
