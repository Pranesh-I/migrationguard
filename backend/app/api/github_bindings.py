"""Administrator-only GitHub repository binding endpoints."""

import ssl
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Request

from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.domain import inventory
from app.integrations.github import bindings
from app.integrations.github.bindings import BindingInput, BindingOut
from app.integrations.github.client import GitHubClient

router = APIRouter(prefix="/environments/{environment_id}/github-binding", tags=["github"])


@router.get("", responses=error_responses(401, 403, 404, 422))
def read(environment_id: UUID, user: CurrentUser, db: DB) -> BindingOut:
    bindings.for_admin(db, environment_id, user.id)
    return BindingOut.model_validate(bindings.current(db, environment_id))


@router.put(
    "", dependencies=[Depends(require_browser_mutation)],
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
def bind(
    environment_id: UUID, payload: BindingInput, request: Request, user: CurrentUser, db: DB,
) -> BindingOut:
    project, environment = bindings.for_admin(db, environment_id, user.id)
    inventory.require_active(project, environment)
    settings = request.app.state.settings
    if settings.github_app_id is None or settings.github_private_key_file is None:
        raise ApiError(503, "github_unavailable", "GitHub App verification is unavailable")
    installed_org = settings.github_installation_organizations.get(payload.installation_id)
    if installed_org != environment.org_id:
        raise ApiError(
            404, "github_repository_unavailable", "GitHub repository or branch unavailable",
        )
    if environment.baseline_snapshot_id != payload.baseline_snapshot_id:
        raise ApiError(404, "not_found", "Approved environment baseline not found")
    with httpx.Client(
        timeout=settings.dependency_timeout_seconds, verify=ssl.create_default_context(),
        trust_env=False,
    ) as http:
        github = GitHubClient(http, settings.github_app_id, settings.github_private_key_file)
        github.verify_repository(
            payload.installation_id, payload.repository_id, payload.base_branch,
        )

    # Recheck eligibility under the existing project write lock after the network call.
    db.expire(project)
    db.expire(environment)
    project, environment = bindings.for_admin(db, environment_id, user.id, write=True)
    inventory.require_active(project, environment)
    if environment.baseline_snapshot_id != payload.baseline_snapshot_id:
        raise ApiError(404, "not_found", "Approved environment baseline not found")
    return BindingOut.model_validate(bindings.save(db, environment, user.id, payload))
