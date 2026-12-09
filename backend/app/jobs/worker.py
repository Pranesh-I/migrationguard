"""Run a bounded analysis segment under an exclusive durable lease."""

import logging
from dataclasses import replace
from uuid import UUID

from celery.exceptions import Reject, SoftTimeLimitExceeded
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.analysis.verdict import RehearsalStatus
from app.core.settings import Settings
from app.db.models import AnalysisEvidenceSnapshot, AnalysisJob, SandboxRun
from app.db.session import Database
from app.jobs import report, sandbox
from app.jobs.celery_app import ANALYSIS_TASK, celery_app, worker_database
from app.jobs.leases import (
    MAX_JOB_ATTEMPTS,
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
    deserialize_result,
    evaluate_static,
    load_inputs,
    parse_inputs,
    serialize_result,
    with_rehearsal,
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


def _continue_rehearsal(db: Session, job_id: UUID) -> bool:
    job = db.scalar(select(AnalysisJob).where(
        AnalysisJob.id == job_id, AnalysisJob.state == "RUNNING",
        AnalysisJob.phase == Phase.REHEARSAL,
    ).with_for_update())
    if job is None or job.lease_expires_at <= db.scalar(select(func.clock_timestamp())):
        return False
    result = sandbox.verified_result(db, job)
    if result is None:
        return False

    lease = Lease(job.id, job.attempt, Phase.REHEARSAL)
    if (result.status == "ERROR" and result.error_code == "retryable_infrastructure"
            and lease.attempt < MAX_JOB_ATTEMPTS):
        return retry_attempt(
            db, lease, error_code="temporary_worker_failure", resume_phase=Phase.EVIDENCE,
        )
    try:
        static = deserialize_result(job.static_result)
    except (ValidationError, ValueError, TypeError):
        return finish_attempt(db, lease, error_code="invalid_static_result")

    merged = with_rehearsal(static, RehearsalStatus(result.status))
    ready = stage_static_result(db, lease, serialize_result(merged))
    return ready is not None and report.finalize(db, ready)


def process_job(
    database: Database, job_id: UUID, *, runner: RehearsalRunner | None = None,
    runner_image_digest: str | None = None,
) -> bool:
    """Run static analysis and finalize the report under the current fence."""
    with database.session() as db:
        lease = claim_job(
            db, job_id, (Phase.PREPARE, Phase.PARSE, Phase.EVIDENCE, Phase.REPORT_READY),
        )
        if lease is None:
            return _continue_rehearsal(db, job_id)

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
            eligible = (
                runner is None and runner_image_digest is not None and projection.complete
                and sandbox.assess_inputs(inputs, runner_image_digest).decision == "ELIGIBLE"
            )
            with database.session() as db:
                if eligible:
                    pending = replace(result, rehearsal_required=True)
                    if stage_static_result(
                        db, lease, serialize_result(pending), phase=Phase.REHEARSAL,
                    ) is None:
                        return False
                    db.add(SandboxRun(
                        job_id=job_id, attempt=lease.attempt, image_digest=runner_image_digest,
                    ))
                    return True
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
    digest = Settings().runner_image_digest
    if process_job(worker_database(), identifier, runner_image_digest=digest):
        logger.info("analysis_segment_processed job_id=%s", identifier)
