"""Run a bounded analysis segment under an exclusive durable lease."""

import logging
from uuid import UUID

from celery.exceptions import Reject, SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.db.models import AnalysisEvidenceSnapshot, AnalysisJob
from app.db.session import Database
from app.jobs.celery_app import ANALYSIS_TASK, celery_app, worker_database
from app.jobs.leases import (
    Lease,
    Phase,
    claim_job,
    defer_phase,
    finish_attempt,
    heartbeat,
    retry_attempt,
)

logger = logging.getLogger(__name__)


class RetryableJobError(RuntimeError):
    """A temporary failure that can be retried from the last durable phase."""


class PermanentJobError(RuntimeError):
    """Frozen inputs cannot be processed by this worker."""


def _prepare(database: Database, lease: Lease) -> None:
    with database.session() as db:
        version = db.scalar(
            select(AnalysisEvidenceSnapshot.evidence["format_version"].astext)
            .join(AnalysisJob, AnalysisJob.evidence_snapshot_id == AnalysisEvidenceSnapshot.id)
            .where(AnalysisJob.id == lease.job_id, AnalysisJob.attempt == lease.attempt)
        )
        if version != "1":
            raise PermanentJobError("Unrecognized frozen evidence format")


def process_job(database: Database, job_id: UUID) -> bool:
    """Claim and validate the frozen input envelope, then checkpoint for parsing."""
    with database.session() as db:
        lease = claim_job(db, job_id, (Phase.PREPARE,))
    if lease is None:
        return False
    with database.session() as db:
        if not heartbeat(db, lease):
            return False

    try:
        _prepare(database, lease)
    except (RetryableJobError, OperationalError, SoftTimeLimitExceeded):
        with database.session() as db:
            return retry_attempt(db, lease, error_code="temporary_worker_failure")
    except PermanentJobError:
        with database.session() as db:
            return finish_attempt(db, lease, error_code="invalid_frozen_input")
    with database.session() as db:
        return defer_phase(db, lease, Phase.PARSE)


@celery_app.task(name=ANALYSIS_TASK)
def run_analysis(job_id: str) -> None:
    if not isinstance(job_id, str) or len(job_id) != 36:
        raise Reject("Expected a job UUID", requeue=False)
    try:
        identifier = UUID(job_id)
    except ValueError:
        raise Reject("Expected a job UUID", requeue=False) from None
    if process_job(worker_database(), identifier):
        logger.info("analysis_segment_processed job_id=%s", identifier)
