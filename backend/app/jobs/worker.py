"""Run a bounded analysis segment under an exclusive durable lease."""

import logging
from uuid import UUID

from celery.exceptions import Reject, SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.db.models import AnalysisEvidenceSnapshot, AnalysisJob
from app.db.session import Database
from app.jobs import report
from app.jobs.celery_app import ANALYSIS_TASK, celery_app, worker_database
from app.jobs.leases import (
    Lease,
    Phase,
    checkpoint,
    claim_job,
    finish_attempt,
    retry_attempt,
    stage_static_result,
)
from app.jobs.pipeline import (
    InvalidAnalysisInputs,
    RehearsalRunner,
    evaluate_static,
    load_inputs,
    parse_inputs,
    serialize_result,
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


def process_job(
    database: Database, job_id: UUID, *, runner: RehearsalRunner | None = None,
) -> bool:
    """Run static analysis and finalize the report under the current fence."""
    with database.session() as db:
        lease = claim_job(
            db, job_id, (Phase.PREPARE, Phase.PARSE, Phase.EVIDENCE, Phase.REPORT_READY),
        )
    if lease is None:
        return False

    try:
        if lease.phase != Phase.REPORT_READY:
            if lease.phase == Phase.PREPARE:
                _prepare(database, lease)
                with database.session() as db:
                    advanced = checkpoint(db, lease, Phase.PARSE)
                if advanced is None:
                    return False
                lease = advanced
            with database.session() as db:
                inputs = load_inputs(db, job_id)
            # The projection can be reproduced from pinned inputs after an evidence-phase retry.
            projection = parse_inputs(inputs)
            with database.session() as db:
                advanced = checkpoint(db, lease, Phase.EVIDENCE)
            if advanced is None:
                return False
            lease = advanced
            result = evaluate_static(inputs, projection, runner)
            with database.session() as db:
                advanced = stage_static_result(db, lease, serialize_result(result))
            if advanced is None:
                return False
            lease = advanced
        with database.session() as db:
            return report.finalize(db, lease)
    except (RetryableJobError, OperationalError, SoftTimeLimitExceeded):
        with database.session() as db:
            return retry_attempt(db, lease, error_code="temporary_worker_failure")
    except (PermanentJobError, InvalidAnalysisInputs):
        with database.session() as db:
            return finish_attempt(db, lease, error_code="invalid_frozen_input")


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
