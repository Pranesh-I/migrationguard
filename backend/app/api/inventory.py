"""Browser API for projects, environments, services and deployed versions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import Field
from sqlalchemy import select

from app.api.deps import DB, CurrentUser, OrgAccess, require
from app.api.errors import error_responses
from app.api.schemas.common import Page, Paging
from app.api.schemas.inventory import (
    DeployInput,
    DeploymentOut,
    EnvironmentInput,
    EnvironmentOut,
    EnvironmentPatch,
    ProjectInput,
    ProjectOut,
    ProjectPatch,
    RetireInput,
    ServiceInput,
    ServiceOut,
    ServicePatch,
)
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.db.models import Deployment, Environment, Membership, Project, Service
from app.domain import inventory
from app.domain.policy import Permission

router = APIRouter(tags=["inventory"], responses=error_responses(401, 403, 404, 422))
OrgViewer = Annotated[OrgAccess, Depends(require(Permission.VIEW))]
InventoryAdmin = Annotated[OrgAccess, Depends(require(Permission.MANAGE_INVENTORY))]
browser_mutation = [Depends(require_browser_mutation)]


@router.get("/orgs/{org}/projects")
def list_projects(
    access: OrgViewer, db: DB, paging: Paging, include_archived: bool = False,
) -> Page[ProjectOut]:
    query = select(Project).where(Project.org_id == access.org.id)
    if not include_archived:
        query = query.where(Project.archived_at.is_(None))
    rows, cursor = inventory.page(db, query, Project, paging.limit, paging.cursor)
    return Page[ProjectOut](
        items=[ProjectOut.model_validate(row) for row in rows], next_cursor=cursor,
    )


@router.post(
    "/orgs/{org}/projects", status_code=201, dependencies=browser_mutation,
    responses=error_responses(409),
)
def create_project(body: ProjectInput, access: InventoryAdmin, db: DB) -> ProjectOut:
    row = inventory.create(db, Project(org_id=access.org.id, slug=body.slug), access.user.id)
    return ProjectOut.model_validate(row)


@router.get("/projects/{project_id}")
def read_project(project_id: UUID, user: CurrentUser, db: DB) -> ProjectOut:
    return ProjectOut.model_validate(inventory.get_project(db, project_id, user.id))


@router.patch(
    "/projects/{project_id}", dependencies=browser_mutation, responses=error_responses(409),
)
def update_project(project_id: UUID, body: ProjectPatch, user: CurrentUser, db: DB) -> ProjectOut:
    project = inventory.get_project(db, project_id, user.id, write=True)
    return ProjectOut.model_validate(inventory.update_resource(
        db, project, user.id, body.changes(), archive=body.status == "archived",
    ))


@router.get("/projects/{project_id}/environments")
def list_environments(
    project_id: UUID, user: CurrentUser, db: DB, paging: Paging, include_archived: bool = False,
) -> Page[EnvironmentOut]:
    project = inventory.get_project(db, project_id, user.id)
    query = inventory.children(Environment, project)
    if not include_archived:
        query = query.where(Environment.archived_at.is_(None))
    rows, cursor = inventory.page(db, query, Environment, paging.limit, paging.cursor)
    return Page[EnvironmentOut](
        items=[EnvironmentOut.model_validate(row) for row in rows], next_cursor=cursor,
    )


@router.post(
    "/projects/{project_id}/environments", status_code=201, dependencies=browser_mutation,
    responses=error_responses(409),
)
def create_environment(
    project_id: UUID, body: EnvironmentInput, user: CurrentUser, db: DB,
) -> EnvironmentOut:
    project = inventory.get_project(db, project_id, user.id, write=True)
    inventory.require_active(project)
    row = Environment(org_id=project.org_id, project_id=project.id, **body.model_dump())
    return EnvironmentOut.model_validate(inventory.create(db, row, user.id))


@router.get("/projects/{project_id}/environments/{environment_id}")
def read_environment(
    project_id: UUID, environment_id: UUID, user: CurrentUser, db: DB,
) -> EnvironmentOut:
    project = inventory.get_project(db, project_id, user.id)
    row = inventory.get_child(db, Environment, project, environment_id)
    return EnvironmentOut.model_validate(row)


@router.patch(
    "/projects/{project_id}/environments/{environment_id}", dependencies=browser_mutation,
    responses=error_responses(409),
)
def update_environment(
    project_id: UUID, environment_id: UUID, body: EnvironmentPatch, user: CurrentUser, db: DB,
) -> EnvironmentOut:
    project = inventory.get_project(db, project_id, user.id, write=True)
    environment = inventory.get_child(db, Environment, project, environment_id)
    inventory.require_active(project)
    return EnvironmentOut.model_validate(inventory.update_resource(
        db, environment, user.id, body.changes(), archive=body.status == "archived",
    ))


@router.get("/projects/{project_id}/services")
def list_services(
    project_id: UUID, user: CurrentUser, db: DB, paging: Paging, include_archived: bool = False,
) -> Page[ServiceOut]:
    project = inventory.get_project(db, project_id, user.id)
    query = inventory.children(Service, project)
    if not include_archived:
        query = query.where(Service.archived_at.is_(None))
    rows, cursor = inventory.page(db, query, Service, paging.limit, paging.cursor)
    return Page[ServiceOut](
        items=[ServiceOut.model_validate(row) for row in rows], next_cursor=cursor,
    )


@router.post(
    "/projects/{project_id}/services", status_code=201, dependencies=browser_mutation,
    responses=error_responses(409),
)
def create_service(project_id: UUID, body: ServiceInput, user: CurrentUser, db: DB) -> ServiceOut:
    project = inventory.get_project(db, project_id, user.id, write=True)
    inventory.require_active(project)
    row = Service(org_id=project.org_id, project_id=project.id, **body.model_dump())
    return ServiceOut.model_validate(inventory.create(db, row, user.id))


@router.get("/projects/{project_id}/services/{service_id}")
def read_service(project_id: UUID, service_id: UUID, user: CurrentUser, db: DB) -> ServiceOut:
    project = inventory.get_project(db, project_id, user.id)
    return ServiceOut.model_validate(inventory.get_child(db, Service, project, service_id))


@router.patch(
    "/projects/{project_id}/services/{service_id}", dependencies=browser_mutation,
    responses=error_responses(409),
)
def update_service(
    project_id: UUID, service_id: UUID, body: ServicePatch, user: CurrentUser, db: DB,
) -> ServiceOut:
    project = inventory.get_project(db, project_id, user.id, write=True)
    service = inventory.get_child(db, Service, project, service_id)
    inventory.require_active(project)
    return ServiceOut.model_validate(inventory.update_resource(
        db, service, user.id, body.changes(), archive=body.status == "archived",
    ))


def deployment_scope(
    environment_id: UUID, user: CurrentUser, db: DB, *, write: bool = False,
) -> tuple[Project, Environment]:
    project_id = db.scalar(
        select(Environment.project_id)
        .join(Membership, Membership.org_id == Environment.org_id)
        .where(Environment.id == environment_id, Membership.user_id == user.id)
    )
    if project_id is None:
        raise ApiError(404, "not_found", "Inventory resource not found")
    project = inventory.get_project(db, project_id, user.id, write=write)
    return project, inventory.get_child(db, Environment, project, environment_id)


@router.get("/environments/{environment_id}/deployments")
def list_deployments(
    environment_id: UUID, user: CurrentUser, db: DB, paging: Paging, active_only: bool = False,
) -> Page[DeploymentOut]:
    _, environment = deployment_scope(environment_id, user, db)
    query = inventory.deployments(environment)
    if active_only:
        query = query.where(Deployment.ended_at.is_(None))
    rows, cursor = inventory.page(db, query, Deployment, paging.limit, paging.cursor)
    return Page[DeploymentOut](
        items=[DeploymentOut.model_validate(row) for row in rows], next_cursor=cursor,
    )


@router.post(
    "/environments/{environment_id}/deployments", dependencies=browser_mutation,
    responses={
        **error_responses(409),
        201: {"model": DeploymentOut, "description": "Deployment recorded"},
    },
)
def record_deployment(
    environment_id: UUID, body: Annotated[DeployInput | RetireInput, Field(discriminator="action")],
    user: CurrentUser, db: DB, response: Response,
) -> DeploymentOut:
    project, environment = deployment_scope(environment_id, user, db, write=True)
    if isinstance(body, DeployInput):
        row = inventory.deploy(db, project, environment, body.service_id, body.version, user.id)
        response.status_code = 201
    else:
        row = inventory.retire(db, environment, body.deployment_id, user.id)
    return DeploymentOut.model_validate(row)
