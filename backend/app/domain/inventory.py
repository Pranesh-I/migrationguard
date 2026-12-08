"""Organization-scoped inventory and deployment history."""

from datetime import UTC, datetime
from typing import TypeVar
from uuid import UUID

from sqlalchemy import Select, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.pagination import decode_cursor, encode_cursor
from app.db.models import (
    AnalysisJob,
    AnalysisReport,
    Deployment,
    Environment,
    Membership,
    Migration,
    Project,
    SchemaSnapshot,
    Service,
)
from app.domain import audit
from app.domain.policy import Permission, allows

Resource = TypeVar("Resource", Project, Environment, Service)
PageItem = TypeVar(
    "PageItem", Project, Environment, Service, Deployment, SchemaSnapshot, Migration,
    AnalysisJob, AnalysisReport,
)
Child = TypeVar("Child", Environment, Service)
_UNIQUE_KEYS = {
    "uq_projects_org_id_slug",
    "uq_environments_org_id_project_id_name",
    "uq_services_org_id_project_id_slug",
}


def required(row: PageItem | None) -> PageItem:
    if row is None:
        raise ApiError(404, "not_found", "Inventory resource not found")
    return row


def get_project(
    db: Session,
    project_id: UUID,
    user_id: UUID,
    *,
    write: bool = False,
    permission: Permission | None = None,
) -> Project:
    query = (
        select(Project, Membership.role)
        .join(Membership, Membership.org_id == Project.org_id)
        .where(Project.id == project_id, Membership.user_id == user_id)
    )
    if write:
        # Serialize changes to a project and its children against archive and deploy.
        query = query.with_for_update(of=Project)
    row = db.execute(query).first()
    if row is None:
        raise ApiError(404, "not_found", "Inventory resource not found")
    project, role = row
    if permission is None:
        permission = Permission.MANAGE_INVENTORY if write else Permission.VIEW
    if not allows(role, permission):
        raise ApiError(403, "forbidden", "Your role does not allow this action")
    return project


def children(model: type[Child], project: Project) -> Select[tuple[Child]]:
    return select(model).where(model.org_id == project.org_id, model.project_id == project.id)


def get_child(db: Session, model: type[Child], project: Project, resource_id: UUID) -> Child:
    return required(db.scalar(children(model, project).where(model.id == resource_id)))


def get_environment_scope(
    db: Session, environment_id: UUID, user_id: UUID, *, write: bool = False,
    permission: Permission | None = None,
) -> tuple[Project, Environment]:
    project_id = db.scalar(
        select(Environment.project_id)
        .join(Membership, Membership.org_id == Environment.org_id)
        .where(Environment.id == environment_id, Membership.user_id == user_id)
    )
    if project_id is None:
        raise ApiError(404, "not_found", "Inventory resource not found")
    project = get_project(db, project_id, user_id, write=write, permission=permission)
    return project, get_child(db, Environment, project, environment_id)


def page(
    db: Session, query: Select[tuple[PageItem]], model: type[PageItem],
    limit: int, cursor: str | None,
) -> tuple[list[PageItem], str | None]:
    timestamp = Deployment.started_at if model is Deployment else model.created_at
    if cursor is not None:
        date, row_id = decode_cursor(cursor)
        query = query.where(tuple_(timestamp, model.id) < tuple_(date, row_id))
    query = query.order_by(timestamp.desc(), model.id.desc()).limit(limit + 1)
    rows = list(db.scalars(query))
    if len(rows) <= limit:
        return rows, None
    last = rows[limit - 1]
    date = last.started_at if isinstance(last, Deployment) else last.created_at
    return rows[:limit], encode_cursor(date, last.id)


def require_active(*resources: Project | Environment | Service) -> None:
    if any(resource.archived_at is not None for resource in resources):
        raise ApiError(409, "resource_archived", "Inventory resource is archived")


def _save(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as error:
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if constraint in _UNIQUE_KEYS:
            raise ApiError(409, "inventory_conflict", "That name is already in use") from error
        raise


def create(db: Session, resource: Resource, actor_id: UUID) -> Resource:
    db.add(resource)
    _save(db)
    audit.record(
        db, org_id=resource.org_id, actor_id=actor_id, target_id=resource.id,
        action=audit.Action(f"{resource.__tablename__}.created"),
        target=audit.Target(type(resource).__name__.lower()),
    )
    return resource


def update_resource(
    db: Session, resource: Resource, actor_id: UUID, changes: dict[str, object], *, archive: bool,
) -> Resource:
    if changes:
        require_active(resource)
    archive_now = archive and resource.archived_at is None
    if archive_now:
        active = select(Deployment.id).where(
            Deployment.org_id == resource.org_id, Deployment.ended_at.is_(None),
        )
        if isinstance(resource, Project):
            active = active.where(Deployment.project_id == resource.id)
        elif isinstance(resource, Environment):
            active = active.where(Deployment.environment_id == resource.id)
        else:
            active = active.where(Deployment.service_id == resource.id)
        if db.scalar(active.limit(1)) is not None:
            raise ApiError(409, "active_deployments", "Retire active deployments before archiving")
        resource.archived_at = datetime.now(UTC)
    for field, value in changes.items():
        setattr(resource, field, value)
    if changes or archive_now:
        _save(db)
        action = "archived" if archive_now else "updated"
        audit.record(
            db, org_id=resource.org_id, actor_id=actor_id, target_id=resource.id,
            action=audit.Action(f"{resource.__tablename__}.{action}"),
            target=audit.Target(type(resource).__name__.lower()), details={"fields": list(changes)},
        )
    return resource


def deployments(environment: Environment) -> Select[tuple[Deployment]]:
    return select(Deployment).where(
        Deployment.org_id == environment.org_id,
        Deployment.project_id == environment.project_id,
        Deployment.environment_id == environment.id,
    )


def deploy(
    db: Session, project: Project, environment: Environment,
    service_id: UUID, version: str, actor_id: UUID,
) -> Deployment:
    service = get_child(db, Service, project, service_id)
    require_active(project, environment, service)
    row = Deployment(
        org_id=project.org_id, project_id=project.id, environment_id=environment.id,
        service_id=service.id, version=version, asserted_by=actor_id,
    )
    db.add(row)
    db.flush()
    audit.record(db, org_id=row.org_id, actor_id=actor_id, target_id=row.id,
                 action=audit.Action.DEPLOYED, target=audit.Target.DEPLOYMENT)
    return row


def retire(
    db: Session, environment: Environment, deployment_id: UUID, actor_id: UUID,
) -> Deployment:
    row = required(db.scalar(deployments(environment).where(Deployment.id == deployment_id)))
    if row.ended_at is None:
        row.ended_at = max(datetime.now(UTC), row.started_at)
        audit.record(db, org_id=row.org_id, actor_id=actor_id, target_id=row.id,
                     action=audit.Action.RETIRED, target=audit.Target.DEPLOYMENT)
    return row
