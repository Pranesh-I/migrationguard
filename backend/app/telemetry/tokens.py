"""Issue scoped credentials and authenticate an adapter within its write transaction."""

from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.security import valid_token
from app.db.models import Environment, Membership, Project, Service, ServiceToken
from app.domain import audit, inventory

PREFIX = "mg_telemetry_"


def _new_secret() -> tuple[str, str]:
    secret = PREFIX + token_urlsafe(32)
    return secret, sha256(secret.encode("ascii")).hexdigest()


def issue(
    db: Session, *, actor_id: UUID, environment_id: UUID, service_id: UUID,
) -> tuple[ServiceToken, str]:
    project, environment = inventory.get_environment_scope(db, environment_id, actor_id, write=True)
    service = inventory.get_child(db, Service, project, service_id)
    inventory.require_active(project, environment, service)
    secret, token_hash = _new_secret()
    row = ServiceToken(
        org_id=project.org_id, project_id=project.id, environment_id=environment.id,
        service_id=service.id, target_key=environment.target_key, token_hash=token_hash,
    )
    db.add(row)
    db.flush()
    audit.record_service_token_change(
        db, org_id=row.org_id, actor_id=actor_id, token_id=row.id, action=audit.Action.TOKEN_ISSUED,
    )
    return row, secret


def _managed_token(
    db: Session, token_id: UUID, actor_id: UUID,
) -> tuple[Project, ServiceToken]:
    project_id = db.scalar(
        select(ServiceToken.project_id)
        .join(Membership, Membership.org_id == ServiceToken.org_id)
        .where(ServiceToken.id == token_id, Membership.user_id == actor_id)
    )
    if project_id is None:
        raise ApiError(404, "not_found", "Telemetry token not found")
    project = inventory.get_project(db, project_id, actor_id, write=True)
    row = db.scalar(select(ServiceToken).where(
        ServiceToken.org_id == project.org_id, ServiceToken.project_id == project.id,
        ServiceToken.id == token_id,
    ).with_for_update())
    if row is None:
        raise ApiError(404, "not_found", "Telemetry token not found")
    return project, row


def rotate(db: Session, *, actor_id: UUID, token_id: UUID) -> tuple[ServiceToken, str]:
    project, row = _managed_token(db, token_id, actor_id)
    environment = inventory.get_child(db, Environment, project, row.environment_id)
    service = inventory.get_child(db, Service, project, row.service_id)
    inventory.require_active(project, environment, service)
    if row.revoked_at is not None or row.target_key != environment.target_key:
        raise ApiError(409, "token_inactive", "Telemetry token is inactive")
    # Keep the ID so an adapter retry after rotation still uses the original receipt key.
    secret, row.token_hash = _new_secret()
    audit.record_service_token_change(
        db, org_id=row.org_id, actor_id=actor_id, token_id=row.id,
        action=audit.Action.TOKEN_ROTATED,
    )
    return row, secret


def revoke(db: Session, *, actor_id: UUID, token_id: UUID) -> None:
    _, row = _managed_token(db, token_id, actor_id)
    if row.revoked_at is None:
        row.revoked_at = db.scalar(select(func.now()))
        audit.record_service_token_change(
            db, org_id=row.org_id, actor_id=actor_id, token_id=row.id,
            action=audit.Action.TOKEN_REVOKED,
        )


def authenticate(db: Session, secret: str) -> ServiceToken:
    """Return the sole allowed scope. Use its IDs for every receipt and bucket write."""
    if secret.startswith(PREFIX) and valid_token(secret[len(PREFIX):]):
        row = db.scalar(
            select(ServiceToken)
            .join(Project, and_(
                Project.id == ServiceToken.project_id, Project.org_id == ServiceToken.org_id,
            ))
            .join(Environment, and_(
                Environment.id == ServiceToken.environment_id,
                Environment.org_id == ServiceToken.org_id,
                Environment.project_id == ServiceToken.project_id,
            ))
            .join(Service, and_(
                Service.id == ServiceToken.service_id, Service.org_id == ServiceToken.org_id,
                Service.project_id == ServiceToken.project_id,
            ))
            .where(
                ServiceToken.token_hash == sha256(secret.encode("ascii")).hexdigest(),
                ServiceToken.revoked_at.is_(None),
                Environment.target_key == ServiceToken.target_key,
                Project.archived_at.is_(None), Environment.archived_at.is_(None),
                Service.archived_at.is_(None),
            )
            # Share the lock across batches, and make rotation/revocation wait for their writes.
            .with_for_update(read=True, of=ServiceToken)
        )
        if row is not None:
            return row
    raise ApiError(401, "invalid_telemetry_token", "Invalid telemetry token")
