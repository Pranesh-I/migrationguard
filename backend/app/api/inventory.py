"""Browser API for projects, environments, services and deployed versions."""

from datetime import datetime
from typing import Annotated, Generic, Literal, Self, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    model_validator,
)
from sqlalchemy import select

from app.api.deps import DB, CurrentUser, OrgAccess, require
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.db.models import Deployment, Environment, Membership, Project, Service
from app.domain import inventory
from app.domain.policy import Permission

router = APIRouter(tags=["inventory"])
OrgViewer = Annotated[OrgAccess, Depends(require(Permission.VIEW))]
InventoryAdmin = Annotated[OrgAccess, Depends(require(Permission.MANAGE_INVENTORY))]
browser_mutation = [Depends(require_browser_mutation)]
Slug = Annotated[str, StringConstraints(max_length=63, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]
TextPattern = r"^[^\x00]+$"
Name = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=TextPattern)]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=255, pattern=TextPattern)]
RepositoryURL = Annotated[str, StringConstraints(max_length=2048, pattern=TextPattern)]
AllowedSchemas = Annotated[list[Name], Field(max_length=256)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProjectInput(Input):
    slug: Slug


class EnvironmentInput(Input):
    name: Name
    target_key: Identifier
    allowed_schemas: AllowedSchemas


class ServiceInput(Input):
    slug: Slug
    repository_url: RepositoryURL | None = None


class ResourcePatch(Input):
    status: Literal["archived"] | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        fields = self.model_dump(exclude_unset=True)
        if not fields or any(
            value is None for key, value in fields.items() if key != "repository_url"
        ):
            raise ValueError("Supply at least one change and use null only to clear repository_url")
        return self

    def changes(self) -> dict[str, object]:
        return self.model_dump(exclude_unset=True, exclude={"status"})


class ProjectPatch(ResourcePatch):
    slug: Slug | None = None


class EnvironmentPatch(ResourcePatch):
    name: Name | None = None
    target_key: Identifier | None = None
    allowed_schemas: AllowedSchemas | None = None


class ServicePatch(ResourcePatch):
    slug: Slug | None = None
    repository_url: RepositoryURL | None = None


class ResourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    created_at: datetime
    archived_at: datetime | None

    @computed_field
    @property
    def status(self) -> Literal["active", "archived"]:
        return "active" if self.archived_at is None else "archived"


class ProjectOut(ResourceOut):
    slug: str


class EnvironmentOut(ResourceOut):
    project_id: UUID
    name: str
    target_key: str
    allowed_schemas: list[str]


class ServiceOut(ResourceOut):
    project_id: UUID
    slug: str
    repository_url: str | None


class DeployInput(Input):
    action: Literal["deploy"]
    service_id: UUID
    version: Identifier


class RetireInput(Input):
    action: Literal["retire"]
    deployment_id: UUID


class DeploymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    project_id: UUID
    environment_id: UUID
    service_id: UUID
    version: str
    started_at: datetime
    ended_at: datetime | None
    asserted_by: UUID


Item = TypeVar("Item", ProjectOut, EnvironmentOut, ServiceOut, DeploymentOut)


class Page(BaseModel, Generic[Item]):
    items: list[Item]
    next_cursor: str | None


class Pagination:
    def __init__(
        self, limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: Annotated[str | None, Query(min_length=1, max_length=96)] = None,
    ) -> None:
        self.limit = limit
        self.cursor = cursor


Paging = Annotated[Pagination, Depends()]


@router.get("/orgs/{org}/projects")
def list_projects(
    access: OrgViewer, db: DB, paging: Paging, include_archived: bool = False,
) -> Page[ProjectOut]:
    query = select(Project).where(Project.org_id == access.org.id)
    if not include_archived:
        query = query.where(Project.archived_at.is_(None))
    rows, cursor = inventory.page(db, query, Project, paging.limit, paging.cursor)
    return Page(items=[ProjectOut.model_validate(row) for row in rows], next_cursor=cursor)


@router.post("/orgs/{org}/projects", status_code=201, dependencies=browser_mutation)
def create_project(body: ProjectInput, access: InventoryAdmin, db: DB) -> ProjectOut:
    row = inventory.create(db, Project(org_id=access.org.id, slug=body.slug), access.user.id)
    return ProjectOut.model_validate(row)


@router.get("/projects/{project_id}")
def read_project(project_id: UUID, user: CurrentUser, db: DB) -> ProjectOut:
    return ProjectOut.model_validate(inventory.get_project(db, project_id, user.id))


@router.patch("/projects/{project_id}", dependencies=browser_mutation)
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
    return Page(items=[EnvironmentOut.model_validate(row) for row in rows], next_cursor=cursor)


@router.post("/projects/{project_id}/environments", status_code=201, dependencies=browser_mutation)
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


@router.patch("/projects/{project_id}/environments/{environment_id}", dependencies=browser_mutation)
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
    return Page(items=[ServiceOut.model_validate(row) for row in rows], next_cursor=cursor)


@router.post("/projects/{project_id}/services", status_code=201, dependencies=browser_mutation)
def create_service(project_id: UUID, body: ServiceInput, user: CurrentUser, db: DB) -> ServiceOut:
    project = inventory.get_project(db, project_id, user.id, write=True)
    inventory.require_active(project)
    row = Service(org_id=project.org_id, project_id=project.id, **body.model_dump())
    return ServiceOut.model_validate(inventory.create(db, row, user.id))


@router.get("/projects/{project_id}/services/{service_id}")
def read_service(project_id: UUID, service_id: UUID, user: CurrentUser, db: DB) -> ServiceOut:
    project = inventory.get_project(db, project_id, user.id)
    return ServiceOut.model_validate(inventory.get_child(db, Service, project, service_id))


@router.patch("/projects/{project_id}/services/{service_id}", dependencies=browser_mutation)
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
    return Page(items=[DeploymentOut.model_validate(row) for row in rows], next_cursor=cursor)


@router.post(
    "/environments/{environment_id}/deployments", dependencies=browser_mutation,
    responses={201: {"model": DeploymentOut, "description": "Deployment recorded"}},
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
