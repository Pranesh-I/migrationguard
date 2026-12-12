"""Receive GitHub App webhooks on a dedicated, signature-authenticated route."""

import hmac
import json
import logging
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel

from app.api.errors import error_responses
from app.api.request_body import bounded_json
from app.core.errors import ApiError
from app.integrations.github import intake

MAX_GITHUB_WEBHOOK_BYTES = 1024 * 1024
_SIGNATURE = re.compile(r"sha256=[a-f0-9]{64}")
_EVENT = re.compile(r"[a-z_]{1,64}")
router = APIRouter(prefix="/webhooks", tags=["github"])
logger = logging.getLogger(__name__)


class WebhookReceipt(BaseModel):
    status: Literal["accepted", "duplicate"]
    delivery_id: UUID


@dataclass(frozen=True)
class _Verified:
    id: UUID
    body_sha256: str
    delivery: intake.Delivery | None


def _header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    return values[0] if len(values) == 1 else ""


async def _verify(request: Request) -> _Verified:
    settings = request.app.state.settings
    secret = settings.github_webhook_secret
    if secret is None or not secret.get_secret_value():
        raise ApiError(503, "github_webhook_unavailable", "GitHub webhook is not configured")
    signature = _header(request, "x-hub-signature-256")
    if not _SIGNATURE.fullmatch(signature):
        raise ApiError(401, "invalid_github_signature", "Invalid GitHub webhook signature")
    body = await bounded_json(
        request, limit=MAX_GITHUB_WEBHOOK_BYTES, expected="Send a JSON GitHub delivery",
        too_large="github_payload_too_large",
        limit_message="GitHub delivery exceeds the byte limit",
    )
    expected = "sha256=" + hmac.digest(secret.get_secret_value().encode(), body, "sha256").hex()
    if not hmac.compare_digest(signature, expected):
        raise ApiError(401, "invalid_github_signature", "Invalid GitHub webhook signature")
    event = _header(request, "x-github-event")
    delivery = _header(request, "x-github-delivery")
    try:
        delivery_id = UUID(delivery)
        if str(delivery_id) != delivery.lower() or not _EVENT.fullmatch(event):
            raise ValueError
    except ValueError:
        raise ApiError(422, "invalid_github_delivery", "Invalid GitHub delivery headers") from None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ApiError(422, "invalid_github_payload", "Invalid GitHub webhook payload") from None
    if not isinstance(payload, dict):
        raise ApiError(422, "invalid_github_payload", "Invalid GitHub webhook payload")
    return _Verified(delivery_id, sha256(body).hexdigest(), intake.normalize(
        event, payload, settings.github_app_id,
    ))


@router.post(
    "/github", status_code=202, response_model=WebhookReceipt,
    responses=error_responses(401, 413, 415, 422, 503)
    | {204: {"description": "Authenticated delivery does not require processing"}},
)
def receive_github(
    request: Request, response: Response, verified: Annotated[_Verified, Depends(_verify)],
) -> WebhookReceipt | Response:
    if verified.delivery is None:
        logger.info("github_webhook delivery_id=%s disposition=ignored", verified.id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    database = request.app.state.database
    if database is None:
        raise ApiError(503, "github_webhook_unavailable", "GitHub webhook storage is unavailable")
    with database.session() as db:
        inserted = intake.record(db, verified.id, verified.body_sha256, verified.delivery)
    status = "accepted" if inserted else "duplicate"
    logger.info("github_webhook delivery_id=%s disposition=%s", verified.id, status)
    response.headers["Cache-Control"] = "no-store"
    return WebhookReceipt(status=status, delivery_id=verified.id)
