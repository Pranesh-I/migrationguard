"""Admin-only credential management. Secrets appear only in issue and rotate responses."""

from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.schemas.common import BodyUUID, Input, Output
from app.core.security import require_browser_mutation
from app.db.models import ServiceToken
from app.telemetry import tokens

router = APIRouter(
    tags=["telemetry tokens"],
    dependencies=[Depends(require_browser_mutation)],
    responses=error_responses(401, 403, 404, 409, 422),
)


class TelemetryTokenInput(Input):
    environment_id: BodyUUID


class IssuedTelemetryToken(Output):
    id: UUID
    environment_id: UUID
    service_id: UUID
    target_key: str
    token: str


def _issued(response: Response, row: ServiceToken, secret: str) -> IssuedTelemetryToken:
    response.headers["Cache-Control"] = "no-store"
    return IssuedTelemetryToken(
        id=row.id, environment_id=row.environment_id, service_id=row.service_id,
        target_key=row.target_key, token=secret,
    )


@router.post("/services/{service_id}/telemetry-tokens", status_code=201)
def issue(
    service_id: UUID, body: TelemetryTokenInput, user: CurrentUser, db: DB, response: Response,
) -> IssuedTelemetryToken:
    row, secret = tokens.issue(
        db, actor_id=user.id, environment_id=body.environment_id, service_id=service_id,
    )
    return _issued(response, row, secret)


@router.post("/telemetry-tokens/{token_id}/rotate")
def rotate(token_id: UUID, user: CurrentUser, db: DB, response: Response) -> IssuedTelemetryToken:
    row, secret = tokens.rotate(db, actor_id=user.id, token_id=token_id)
    return _issued(response, row, secret)


@router.delete("/telemetry-tokens/{token_id}", status_code=204)
def revoke(token_id: UUID, user: CurrentUser, db: DB) -> None:
    tokens.revoke(db, actor_id=user.id, token_id=token_id)
