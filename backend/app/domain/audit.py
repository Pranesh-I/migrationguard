"""Write structured audit evidence in the same transaction as the change."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.orm import Session

from app.core.request_context import request_id
from app.db.models import AuditEvent
from app.domain.policy import Role


class Action(StrEnum):
    REGISTERED = "auth.registered"
    LOGIN = "auth.login"
    LOGIN_FAILED = "auth.login_failed"
    LOGOUT = "auth.logout"
    INVITATION_CREATED = "invitation.created"
    INVITATION_ACCEPTED = "invitation.accepted"
    ROLE_CHANGED = "membership.role_changed"
    PROJECT_CREATED = "projects.created"
    PROJECT_UPDATED = "projects.updated"
    PROJECT_ARCHIVED = "projects.archived"
    ENVIRONMENT_CREATED = "environments.created"
    ENVIRONMENT_UPDATED = "environments.updated"
    ENVIRONMENT_ARCHIVED = "environments.archived"
    SERVICE_CREATED = "services.created"
    SERVICE_UPDATED = "services.updated"
    SERVICE_ARCHIVED = "services.archived"
    DEPLOYED = "deployments.created"
    RETIRED = "deployments.retired"
    SNAPSHOT_IMPORTED = "snapshot.imported"
    MIGRATION_UPLOADED = "migration.uploaded"
    BASELINE_SELECTED = "baseline.selected"
    GITHUB_BINDING_SAVED = "github_binding.saved"
    TOKEN_ISSUED = "service_token.issued"
    TOKEN_ROTATED = "service_token.rotated"
    TOKEN_REVOKED = "service_token.revoked"
    DEPENDENCY_DECLARED = "dependency.declared"
    ANALYSIS_SUBMITTED = "analysis.submitted"
    ANALYSIS_RERUN = "analysis.rerun"


class Target(StrEnum):
    AUTHENTICATION = "authentication"
    USER = "user"
    INVITATION = "invitation"
    PROJECT = "project"
    ENVIRONMENT = "environment"
    SERVICE = "service"
    DEPLOYMENT = "deployment"
    SNAPSHOT = "schema_snapshot"
    MIGRATION = "migration"
    SERVICE_TOKEN = "service_token"
    DECLARED_DEPENDENCY = "declared_dependency"
    ANALYSIS_JOB = "analysis_job"


_INVENTORY_FIELDS = frozenset({"slug", "name", "target_key", "allowed_schemas", "repository_url"})


def _safe_details(details: dict[str, object]) -> dict[str, str | list[str]]:
    """Keep only known metadata and never keep arbitrary strings or nested payloads."""
    safe: dict[str, str | list[str]] = {}
    for key in ("role", "from", "to"):
        value = details.get(key)
        if isinstance(value, str) and value in Role:
            safe[key] = value
    for key in ("snapshot_id", "previous_snapshot_id", "previous_job_id"):
        value = details.get(key)
        if isinstance(value, UUID):
            safe[key] = str(value)
    fields = details.get("fields")
    if isinstance(fields, list):
        allowed = {name for name in fields if isinstance(name, str) and name in _INVENTORY_FIELDS}
        safe["fields"] = sorted(allowed)
    return safe


def record(
    db: Session, *, action: Action, target: Target, target_id: UUID | None,
    org_id: UUID | None = None, actor_id: UUID | None = None,
    details: dict[str, object] | None = None,
) -> None:
    db.add(AuditEvent(
        org_id=org_id,
        actor_user_id=actor_id,
        action=Action(action).value,
        target_type=Target(target).value,
        target_id=str(target_id) if isinstance(target_id, UUID) else "unknown",
        request_id=request_id.get(),
        details=_safe_details(details or {}),
    ))


def record_baseline_selection(
    db: Session, *, org_id: UUID, actor_id: UUID, environment_id: UUID, snapshot_id: UUID,
    previous_snapshot_id: UUID | None,
) -> None:
    record(
        db, action=Action.BASELINE_SELECTED, target=Target.ENVIRONMENT, target_id=environment_id,
        org_id=org_id, actor_id=actor_id,
        details={"snapshot_id": snapshot_id, "previous_snapshot_id": previous_snapshot_id},
    )


def record_service_token_change(
    db: Session, *, org_id: UUID, actor_id: UUID, token_id: UUID, action: Action,
) -> None:
    if action not in {Action.TOKEN_ISSUED, Action.TOKEN_ROTATED, Action.TOKEN_REVOKED}:
        raise ValueError("Expected a service token lifecycle action")
    record(db, action=action, target=Target.SERVICE_TOKEN, target_id=token_id,
           org_id=org_id, actor_id=actor_id)


def retention_candidates(cutoff: datetime, limit: int) -> Select[tuple[UUID]]:
    return (select(AuditEvent.id).where(AuditEvent.created_at < cutoff)
            .order_by(AuditEvent.created_at, AuditEvent.id).limit(limit))


def prune(db: Session, cutoff: datetime, limit: int) -> int:
    candidates = (retention_candidates(cutoff, limit).with_for_update(skip_locked=True)
                  .cte("expired").prefix_with("MATERIALIZED"))
    deleted = db.scalars(
        delete(AuditEvent).where(AuditEvent.id.in_(select(candidates.c.id)))
        .returning(AuditEvent.id)
    )
    return len(deleted.all())
