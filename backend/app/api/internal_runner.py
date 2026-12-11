"""Organization-admin credential issuance and the machine-only lease protocol."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from app.api.deps import DB, CurrentUser
from app.api.request_body import bounded_json
from app.api.schemas.internal_runner import (
    MAX_RESULT_BYTES,
    IssuedCredential,
    ResultReceipt,
    ResultSubmission,
)
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.jobs import sandbox

router = APIRouter(prefix="/internal/runner", include_in_schema=False)
Bearer = Annotated[
    HTTPAuthorizationCredentials | None,
    Depends(HTTPBearer(scheme_name="RunnerBearer", auto_error=False)),
]
BrowserMutation = Depends(require_browser_mutation)
NO_STORE = {"Cache-Control": "no-store"}


@router.post("/environments/{environment_id}/credentials", status_code=201,
             dependencies=[BrowserMutation])
def issue(environment_id: UUID, user: CurrentUser, db: DB, response: Response) -> IssuedCredential:
    row, secret = sandbox.issue(db, environment_id, user.id)
    response.headers.update(NO_STORE)
    return IssuedCredential(id=row.id, environment_id=row.environment_id, token=secret)


@router.delete("/environments/{environment_id}/credentials/{credential_id}", status_code=204,
               dependencies=[BrowserMutation])
def revoke(environment_id: UUID, credential_id: UUID, user: CurrentUser, db: DB) -> None:
    sandbox.revoke(db, environment_id, credential_id, user.id)


def _secret(request: Request, authorization: HTTPAuthorizationCredentials | None) -> str | None:
    if authorization is not None and len(request.headers.getlist("authorization")) == 1:
        return authorization.credentials
    return None


@router.post("/leases")
def claim(request: Request, db: DB, authorization: Bearer) -> Response:
    credential = sandbox.authenticate(db, _secret(request, authorization))
    image_digest = request.app.state.settings.runner_image_digest
    if image_digest is None:
        raise ApiError(503, "runner_unavailable", "Runner broker is not configured")
    payload = sandbox.claim(db, credential, image_digest)
    if payload is None:
        return Response(status_code=204, headers=NO_STORE)
    return Response(payload, media_type="application/json", headers=NO_STORE)


async def _result_body(request: Request) -> ResultSubmission:
    raw = await bounded_json(
        request, limit=MAX_RESULT_BYTES, expected="Send a JSON runner result",
        too_large="runner_result_too_large", limit_message="Runner result exceeds the byte limit",
    )
    try:
        return ResultSubmission.model_validate_json(raw)
    except ValidationError:
        raise ApiError(422, "invalid_runner_result", "Invalid runner result") from None


@router.post("/leases/{run_id}/result")
def record_result(
    run_id: UUID, request: Request, db: DB, authorization: Bearer,
    body: Annotated[ResultSubmission, Depends(_result_body)], response: Response,
) -> ResultReceipt:
    credential = sandbox.authenticate(db, _secret(request, authorization))
    digest = sandbox.record_result(db, credential, run_id, body)
    response.headers.update(NO_STORE)
    return ResultReceipt(result_sha256=digest)
