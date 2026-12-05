from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints, computed_field, model_validator

from app.api.schemas.common import BodyUUID, Input, Output, Slug, UtcTimestamp

_TEXT_PATTERN = r"^[^\x00]+$"
Name = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=_TEXT_PATTERN)]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=255, pattern=_TEXT_PATTERN)]
RepositoryURL = Annotated[str, StringConstraints(max_length=2048, pattern=_TEXT_PATTERN)]
AllowedSchemas = Annotated[list[Name], Field(max_length=256)]


class InventoryInput(Input):
    model_config = ConfigDict(str_strip_whitespace=True)


class ProjectInput(InventoryInput):
    slug: Slug


class EnvironmentInput(InventoryInput):
    name: Name
    target_key: Identifier
    allowed_schemas: AllowedSchemas


class ServiceInput(InventoryInput):
    slug: Slug
    repository_url: RepositoryURL | None = None


class ResourcePatch(InventoryInput):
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


class ResourceOut(Output):
    id: UUID
    org_id: UUID
    created_at: UtcTimestamp
    archived_at: UtcTimestamp | None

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
    baseline_snapshot_id: UUID | None


class ServiceOut(ResourceOut):
    project_id: UUID
    slug: str
    repository_url: str | None


class DeployInput(InventoryInput):
    action: Literal["deploy"]
    service_id: BodyUUID
    version: Identifier


class RetireInput(InventoryInput):
    action: Literal["retire"]
    deployment_id: BodyUUID


class DeploymentOut(Output):
    id: UUID
    org_id: UUID
    project_id: UUID
    environment_id: UUID
    service_id: UUID
    version: str
    started_at: UtcTimestamp
    ended_at: UtcTimestamp | None
    asserted_by: UUID
