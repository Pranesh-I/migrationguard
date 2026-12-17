"""Read jobs and request an authorized rerun."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select

from app.api.analyses import AnalysisAccepted
from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.schemas.common import Page, Paging
from app.api.schemas.jobs import JobStatus
from app.core.security import require_browser_mutation
from app.db.models import AnalysisJob
from app.domain import inventory
from app.domain.policy import Permission, allows
from app.jobs import history

router = APIRouter(tags=["jobs"], responses=error_responses(401, 403, 404, 422))


@router.get("/environments/{environment_id}/jobs")
def list_jobs(environment_id: UUID, user: CurrentUser, db: DB, paging: Paging) -> Page[JobStatus]:
    _, environment = inventory.get_environment_scope(db, environment_id, user.id)
    rows, cursor = inventory.page(
        db,
        select(AnalysisJob).where(*history.environment_jobs(environment)),
        AnalysisJob,
        paging.limit,
        paging.cursor,
    )
    reports = history.linked_reports(db, rows)
    return Page[JobStatus](
        items=[
            JobStatus.model_validate(row).model_copy(update={"report_id": reports.get(row.id)})
            for row in rows
        ],
        next_cursor=cursor,
    )


@router.get(
    "/jobs/{job_id}",
    responses={
        200: {
            "headers": {
                "X-Can-Rerun": {
                    "schema": {"type": "boolean"},
                    "description": "Caller may rerun this job",
                },
            }
        }
    },
)
def get_job(job_id: UUID, response: Response, user: CurrentUser, db: DB) -> JobStatus:
    job, role = history.get_job_access(db, job_id, user.id)
    reports = history.linked_reports(db, [job])
    can_rerun = job.state in ("COMPLETED", "FAILED") and allows(role, Permission.ANALYZE)
    if can_rerun:
        project, environment = inventory.get_environment_scope(db, job.environment_id, user.id)
        can_rerun = (
            project.archived_at is None
            and environment.archived_at is None
            and history.replay_available(db, job)
        )
    response.headers["X-Can-Rerun"] = "true" if can_rerun else "false"
    return JobStatus.model_validate(job).model_copy(update={"report_id": reports.get(job.id)})


@router.post(
    "/jobs/{job_id}/rerun",
    status_code=202,
    dependencies=[Depends(require_browser_mutation)],
    responses=error_responses(409, 503),
)
def rerun_job(
    job_id: UUID, request: Request, response: Response, user: CurrentUser, db: DB
) -> AnalysisAccepted:
    """Queue a new generation from the source job's frozen inputs."""
    source = history.get_job(db, job_id, user.id)
    job = history.rerun(
        db, source, user.id, intake_paused=request.app.state.settings.analysis_intake_paused
    )
    status_url = f"/api/v1/jobs/{job.id}"
    response.headers["Location"] = status_url
    return AnalysisAccepted(job_id=job.id, status_url=status_url)
