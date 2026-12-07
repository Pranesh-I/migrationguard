"""Machine-authenticated ingress for metadata emitted by the SQLAlchemy adapter."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.api.deps import DB
from app.api.errors import error_responses
from app.api.request_body import bounded_json
from app.api.schemas.telemetry import MAX_BATCH_BYTES, QueryBatch, QueryBatchReceipt
from app.core.errors import ApiError
from app.core.security import rate_limit_retry_after
from app.db.models import ServiceToken
from app.telemetry import ingest, tokens

router = APIRouter(tags=["telemetry"], responses=error_responses(401, 413, 415, 422, 429, 503))
bearer = HTTPBearer(scheme_name="TelemetryBearer", auto_error=False)


def _batch_schema() -> dict:
    schema = QueryBatch.model_json_schema()
    definitions = schema.pop("$defs")
    schema["properties"]["observations"]["items"] = definitions["QueryObservation"]
    schema["properties"]["coverage"] = definitions["QueryCoverage"]
    return schema


async def read_batch(request: Request) -> QueryBatch:
    raw = await bounded_json(
        request, limit=MAX_BATCH_BYTES, expected="Send a JSON telemetry batch",
        too_large="telemetry_batch_too_large",
        limit_message="Telemetry request exceeds the byte limit",
    )
    try:
        return QueryBatch.model_validate_json(raw)
    except ValidationError:
        raise ApiError(422, "invalid_telemetry_batch", "Invalid telemetry batch") from None


def _limit_token(request: Request, token: ServiceToken) -> None:
    settings = request.app.state.settings
    broker = request.app.state.broker
    if broker is None:
        raise ApiError(
            503, "telemetry_unavailable", "Telemetry ingestion is temporarily unavailable",
        )
    try:
        retry_after = rate_limit_retry_after(
            broker, f"migrationguard:telemetry-rate:v1:{token.id}",
            limit=settings.telemetry_rate_limit, window=settings.telemetry_rate_window_seconds,
        )
    except RedisError:
        raise ApiError(
            503, "telemetry_unavailable", "Telemetry ingestion is temporarily unavailable",
        ) from None
    if retry_after:
        raise ApiError(429, "rate_limited", "Too many telemetry batches", retry_after=retry_after)


@router.post(
    "/telemetry/query-batches",
    openapi_extra={"requestBody": {
        "required": True, "content": {"application/json": {"schema": _batch_schema()}},
    }},
)
def receive_batch(
    request: Request, response: Response, db: DB,
    authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    body: Annotated[QueryBatch, Depends(read_batch)],
) -> QueryBatchReceipt:
    if authorization is None or len(request.headers.getlist("authorization")) != 1:
        raise ApiError(401, "invalid_telemetry_token", "Invalid telemetry token")
    token = tokens.authenticate(db, authorization.credentials)
    _limit_token(request, token)
    result = ingest.ingest(db, token, body, datetime.now(UTC))
    response.headers["Cache-Control"] = "no-store"
    return result
