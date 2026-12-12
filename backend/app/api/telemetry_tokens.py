"""Admin-only credential management. Secrets appear only in issue and rotate responses."""

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select

from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.schemas.common import BodyUUID, Input, Output, Page, Paging, UtcTimestamp
from app.core.security import require_browser_mutation
from app.db.models import ServiceToken
from app.domain import inventory
from app.domain.policy import Permission
from app.telemetry import tokens

router = APIRouter(
    tags=["telemetry tokens"],
    responses=error_responses(401, 403, 404, 409, 422),
)
browser_mutation = [Depends(require_browser_mutation)]


class TelemetryTokenInput(Input):
    environment_id: BodyUUID


class IssuedTelemetryToken(Output):
    id: UUID
    environment_id: UUID
    service_id: UUID
    target_key: str
    token: str


class TelemetryTokenMetadata(Output):
    id: UUID
    environment_id: UUID
    service_id: UUID
    target_key: str
    created_at: UtcTimestamp
    revoked_at: UtcTimestamp | None


@router.get("/environments/{environment_id}/telemetry-tokens")
def list_tokens(
    environment_id: UUID, user: CurrentUser, db: DB, paging: Paging, response: Response,
) -> Page[TelemetryTokenMetadata]:
    _, environment = inventory.get_environment_scope(
        db, environment_id, user.id, permission=Permission.MANAGE_INVENTORY,
    )
    rows, cursor = inventory.page(
        db, select(ServiceToken).where(
            ServiceToken.org_id == environment.org_id,
            ServiceToken.project_id == environment.project_id,
            ServiceToken.environment_id == environment.id,
        ), ServiceToken, paging.limit, paging.cursor,
    )
    response.headers["Cache-Control"] = "no-store"
    return Page[TelemetryTokenMetadata](
        items=[TelemetryTokenMetadata.model_validate(row) for row in rows], next_cursor=cursor,
    )


def _issued(response: Response, row: ServiceToken, secret: str) -> IssuedTelemetryToken:
    response.headers["Cache-Control"] = "no-store"
    return IssuedTelemetryToken(
        id=row.id, environment_id=row.environment_id, service_id=row.service_id,
        target_key=row.target_key, token=secret,
    )


@router.post("/services/{service_id}/telemetry-tokens", status_code=201,
             dependencies=browser_mutation)
def issue(
    service_id: UUID, body: TelemetryTokenInput, user: CurrentUser, db: DB, response: Response,
) -> IssuedTelemetryToken:
    row, secret = tokens.issue(
        db, actor_id=user.id, environment_id=body.environment_id, service_id=service_id,
    )
    return _issued(response, row, secret)


@router.post("/telemetry-tokens/{token_id}/rotate", dependencies=browser_mutation)
def rotate(token_id: UUID, user: CurrentUser, db: DB, response: Response) -> IssuedTelemetryToken:
    row, secret = tokens.rotate(db, actor_id=user.id, token_id=token_id)
    return _issued(response, row, secret)


@router.delete("/telemetry-tokens/{token_id}", status_code=204, dependencies=browser_mutation)
def revoke(token_id: UUID, user: CurrentUser, db: DB) -> None:
    tokens.revoke(db, actor_id=user.id, token_id=token_id)
