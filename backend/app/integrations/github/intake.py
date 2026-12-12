"""Reduce authenticated GitHub deliveries to the fields needed for processing."""

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import GitHubDelivery, GitHubDeliveryOutbox
from app.integrations.github.bindings import GitHubId

_ACTIONS = {
    "pull_request": frozenset({"opened", "reopened", "synchronize", "ready_for_review", "closed"}),
    "check_run": frozenset({"rerequested"}),
}
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class _Identity(BaseModel):
    id: GitHubId


class _Ref(BaseModel):
    sha: Sha
    repo: _Identity | None


class _BaseRef(_Ref):
    repo: _Identity
    ref: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00-\x20\x7f]+$")


class _PullRequest(BaseModel):
    number: GitHubId
    head: _Ref
    base: _BaseRef


class _CheckRun(BaseModel):
    id: GitHubId
    head_sha: Sha
    app: _Identity | None


class _Envelope(BaseModel):
    installation: _Identity
    repository: _Identity


class _PullRequestDelivery(_Envelope):
    pull_request: _PullRequest


class _CheckRunDelivery(_Envelope):
    check_run: _CheckRun
    sender: "_Sender | None" = None


class _Sender(BaseModel):
    login: str = Field(pattern=r"^[a-zA-Z0-9-]{1,39}$")


@dataclass(frozen=True)
class Delivery:
    installation_id: int
    repository_id: int
    event: str
    action: str
    context: dict[str, str | int | None]


def _invalid_payload() -> ApiError:
    return ApiError(422, "invalid_github_payload", "Invalid GitHub webhook payload")


def normalize(event: str, payload: dict, app_id: int | None) -> Delivery | None:
    if event not in _ACTIONS:
        return None
    action = payload.get("action")
    if not isinstance(action, str):
        raise _invalid_payload()
    if action not in _ACTIONS[event]:
        return None
    try:
        if event == "pull_request":
            parsed = _PullRequestDelivery.model_validate(payload)
            pr = parsed.pull_request
            if parsed.repository.id != pr.base.repo.id:
                raise _invalid_payload()
            context = {
                "pull_request_number": pr.number, "base_ref": pr.base.ref,
                "base_sha": pr.base.sha, "head_sha": pr.head.sha,
                "head_repository_id": pr.head.repo.id if pr.head.repo else None,
            }
            return Delivery(parsed.installation.id, parsed.repository.id, event, action, context)
        check_delivery = _CheckRunDelivery.model_validate(payload)
        check = check_delivery.check_run
        if check.app is None or check.app.id != app_id:
            return None
        context = {"check_run_id": check.id, "head_sha": check.head_sha}
        if check_delivery.sender is not None:
            context["sender_login"] = check_delivery.sender.login
        return Delivery(
            check_delivery.installation.id, check_delivery.repository.id, event, action,
            context,
        )
    except ValidationError:
        raise _invalid_payload() from None


def record(db: Session, delivery_id: UUID, body_sha256: str, delivery: Delivery) -> bool:
    # The signature covers the body, not the delivery header, so deduplicate both.
    inserted = db.scalar(
        insert(GitHubDelivery).values(
            id=delivery_id, body_sha256=body_sha256, installation_id=delivery.installation_id,
            repository_id=delivery.repository_id, event=delivery.event, action=delivery.action,
            context=delivery.context,
        ).on_conflict_do_nothing().returning(GitHubDelivery.id)
    )
    if inserted is None:
        return False
    db.add(GitHubDeliveryOutbox(delivery_id=inserted))
    return True
