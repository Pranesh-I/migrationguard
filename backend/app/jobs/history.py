"""Tenant-scoped read queries and audited reruns for jobs."""

from hashlib import sha256
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import (
    AnalysisEvidenceSnapshot,
    AnalysisJob,
    AnalysisReport,
    Environment,
    Membership,
    Migration,
)
from app.domain import audit, inventory
from app.domain.policy import Permission, allows
from app.jobs.leases import enqueue_analysis


def visible_jobs(actor_id: UUID):
    return select(AnalysisJob).join(
        Membership,
        (Membership.org_id == AnalysisJob.org_id) & (Membership.user_id == actor_id),
    )


def environment_jobs(environment: Environment):
    return (
        AnalysisJob.org_id == environment.org_id,
        AnalysisJob.project_id == environment.project_id,
        AnalysisJob.environment_id == environment.id,
    )


def get_job_access(db: Session, job_id: UUID, actor_id: UUID) -> tuple[AnalysisJob, str]:
    row = db.execute(
        visible_jobs(actor_id)
        .add_columns(Membership.role)
        .where(
            AnalysisJob.id == job_id,
        )
    ).one_or_none()
    if row is None or not allows(row.role, Permission.VIEW):
        raise ApiError(404, "not_found", "Job not found")
    return row[0], row[1]


def get_job(db: Session, job_id: UUID, actor_id: UUID) -> AnalysisJob:
    return get_job_access(db, job_id, actor_id)[0]


def linked_reports(db: Session, jobs: list[AnalysisJob]) -> dict[UUID, UUID]:
    completed = [job.id for job in jobs if job.state == "COMPLETED"]
    if not completed:
        return {}
    return {
        job_id: report_id
        for job_id, report_id in db.execute(
            select(AnalysisReport.job_id, AnalysisReport.id).where(
                AnalysisReport.job_id.in_(completed),
            )
        )
    }


def replay_available(db: Session, job: AnalysisJob) -> bool:
    frozen = db.get(AnalysisEvidenceSnapshot, job.evidence_snapshot_id)
    return (
        frozen.inputs_expired_at is None
        and db.get(Migration, frozen.migration_id).inputs_expired_at is None
    )


def rerun(
    db: Session, original: AnalysisJob, actor_id: UUID, *, intake_paused: bool = False
) -> AnalysisJob:
    project, environment = inventory.get_environment_scope(
        db,
        original.environment_id,
        actor_id,
        write=True,
        permission=Permission.ANALYZE,
    )
    inventory.require_active(project, environment)
    if intake_paused:
        raise ApiError(503, "analysis_intake_paused", "Analysis intake is paused", retry_after=60)
    if original.state not in ("COMPLETED", "FAILED"):
        raise ApiError(409, "job_pending", "Wait for the source job to finish before rerunning")
    if not replay_available(db, original):
        raise ApiError(
            409, "inputs_expired", "Retained input hashes remain; exact replay has expired"
        )

    # The project lock serializes reruns of the same frozen submission.
    generation = (
        db.scalar(
            select(func.max(AnalysisJob.rerun_generation)).where(
                AnalysisJob.evidence_snapshot_id == original.evidence_snapshot_id,
            )
        )
        + 1
    )
    if generation > 2147483647:
        raise ApiError(409, "rerun_generation_exhausted", "Rerun generation is exhausted")
    input_key = sha256(
        f"rerun:{original.evidence_snapshot_id}:{original.input_key}:{generation}".encode(),
    ).hexdigest()
    job = AnalysisJob(
        org_id=project.org_id,
        project_id=project.id,
        environment_id=environment.id,
        evidence_snapshot_id=original.evidence_snapshot_id,
        requested_by=actor_id,
        input_key=input_key,
        rerun_generation=generation,
    )
    db.add(job)
    db.flush()
    enqueue_analysis(db, job.id)
    audit.record(
        db,
        action=audit.Action.ANALYSIS_RERUN,
        target=audit.Target.ANALYSIS_JOB,
        target_id=job.id,
        org_id=job.org_id,
        actor_id=actor_id,
        details={"previous_job_id": original.id},
    )
    return job
