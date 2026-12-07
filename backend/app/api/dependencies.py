"""Authorized dependency exploration and manual dependency declarations."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.schemas.common import Paging, UtcTimestamp
from app.api.schemas.dependencies import (
    DeclarationInput,
    DeclarationOut,
    DependencyExplorer,
    ObjectName,
    VersionName,
)
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.db.models import DeclaredDependency, Service
from app.domain import audit, inventory
from app.telemetry import coverage

router = APIRouter(tags=["dependencies"], responses=error_responses(401, 403, 404, 422))


@router.get("/environments/{environment_id}/dependencies")
def list_dependencies(
    environment_id: UUID, user: CurrentUser, db: DB, paging: Paging,
    service_id: UUID | None = None,
    version: VersionName | None = None,
    schema_name: Annotated[ObjectName | None, Query(alias="schema")] = None,
    table_name: Annotated[ObjectName | None, Query(alias="table")] = None,
    column_name: Annotated[ObjectName | None, Query(alias="column")] = None,
    evidence_as_of: UtcTimestamp | None = None,
    baseline_snapshot_id: UUID | None = None,
) -> DependencyExplorer:
    """Read retained dependency evidence and per-version coverage at a UTC cutoff.

    Object and version filters match exact names. Coverage gaps can apply to the entire
    version. Reuse the returned cutoff and baseline snapshot ID when requesting later pages.
    """
    project, environment = inventory.get_environment_scope(db, environment_id, user.id)
    if service_id is not None:
        inventory.get_child(db, Service, project, service_id)
    now = datetime.now(UTC)
    cutoff = evidence_as_of or now
    if cutoff > now:
        raise ApiError(422, "invalid_evidence_cutoff", "Evidence cutoff cannot be in the future")
    return coverage.explore(
        db, environment, cutoff,
        coverage.EvidenceFilters(service_id, version, schema_name, table_name, column_name),
        limit=paging.limit, cursor=paging.cursor, pinned_snapshot_id=baseline_snapshot_id,
        use_current_baseline=evidence_as_of is None,
    )


@router.post(
    "/environments/{environment_id}/declared-dependencies", status_code=201,
    dependencies=[Depends(require_browser_mutation)], responses=error_responses(409),
)
def declare_dependency(
    environment_id: UUID, body: DeclarationInput, user: CurrentUser, db: DB,
) -> DeclarationOut:
    """Record an expiring dependency declaration with its author and provenance."""
    project, environment = inventory.get_environment_scope(db, environment_id, user.id, write=True)
    service = inventory.get_child(db, Service, project, body.service_id)
    inventory.require_active(project, environment, service)
    if body.schema_name not in environment.allowed_schemas:
        raise ApiError(422, "schema_not_allowed", "Dependency schema is outside the allowlist")
    if body.expires_at <= db.scalar(select(func.now())):
        raise ApiError(422, "invalid_dependency_expiry", "Dependency expiry must be in the future")
    row = DeclaredDependency(
        org_id=project.org_id, project_id=project.id, environment_id=environment.id,
        declared_by=user.id, **body.model_dump(),
    )
    db.add(row)
    db.flush()
    audit.record(
        db, org_id=row.org_id, actor_id=user.id, target_id=row.id,
        action=audit.Action.DEPENDENCY_DECLARED, target=audit.Target.DECLARED_DEPENDENCY,
    )
    return DeclarationOut.model_validate(row)
