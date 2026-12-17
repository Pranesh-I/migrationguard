"""Accept an analysis and return its durable job reference."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import Field
from sqlalchemy.exc import DBAPIError

from app.api.deps import PresentedSession, current_account
from app.api.errors import error_responses
from app.api.schemas.common import BodyUUID, Input, Output
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.db.session import Database
from app.domain import auth
from app.jobs import submit

router = APIRouter(tags=["analyses"], responses=error_responses(401, 403, 404, 409, 422, 503))
IdempotencyKey = Annotated[
    str | None,
    Header(alias="Idempotency-Key", min_length=1, max_length=255, pattern=r"^[!-~]+$"),
]


class AnalysisSubmission(Input):
    baseline_snapshot_id: BodyUUID | None = None
    rerun_generation: Annotated[int, Field(ge=0, le=2147483647)] = 0


class AnalysisAccepted(Output):
    job_id: UUID
    status_url: str


@router.post(
    "/migrations/{migration_id}/analyses", status_code=202,
    dependencies=[Depends(require_browser_mutation)],
    responses={202: {"headers": {"Location": {"schema": {"type": "string"}}}}},
)
def submit_analysis(
    migration_id: UUID, request: Request, response: Response,
    session_token: PresentedSession = None,
    idempotency_key: IdempotencyKey = None,
    body: AnalysisSubmission | None = None,
) -> AnalysisAccepted:
    """Submit an analysis. Replay the same request with the same key to recover its job ID."""
    if len(request.headers.getlist("idempotency-key")) > 1:
        raise ApiError(422, "invalid_request", "Send at most one Idempotency-Key")
    options = body or AnalysisSubmission()
    database: Database = request.app.state.database
    for _ in range(3):
        try:
            with database.session() as db:
                # Pin one MVCC view for authorization, inputs, and every telemetry query.
                db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                user = current_account(auth.current_user(db, session_token))
                job = submit.submit(
                    db, migration_id=migration_id, actor_id=user.id,
                    baseline_snapshot_id=options.baseline_snapshot_id,
                    rerun_generation=options.rerun_generation, idempotency_key=idempotency_key,
                    intake_paused=request.app.state.settings.analysis_intake_paused,
                )
                job_id = job.id
        except DBAPIError as error:
            if not submit.retryable_conflict(error):
                raise
        else:
            status_url = f"/api/v1/jobs/{job_id}"
            response.headers["Location"] = status_url
            return AnalysisAccepted(job_id=job_id, status_url=status_url)
    raise ApiError(503, "analysis_submission_busy", "Retry the analysis submission")
