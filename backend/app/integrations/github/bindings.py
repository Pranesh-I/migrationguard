"""Store verified GitHub bindings within an administrator's environment scope."""

from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import Environment, GitHubBinding, Project
from app.domain import audit, inventory
from app.domain.policy import Permission

GitHubId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
RefPath = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9._/-]+$")]


class BindingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    installation_id: GitHubId
    repository_id: GitHubId
    base_branch: RefPath
    sql_directory: RefPath
    baseline_snapshot_id: UUID

    @model_validator(mode="after")
    def validate_paths(self) -> Self:
        branch = self.base_branch
        if (
            branch.startswith("-") or branch.endswith(".") or ".." in branch
            or any(not part or part.startswith(".") or part.endswith(".lock")
                   for part in branch.split("/"))
        ):
            raise ValueError("Provide a valid GitHub base branch")
        if any(part in ("", ".", "..") for part in self.sql_directory.split("/")):
            raise ValueError("Provide a repository-relative SQL directory")
        return self


class BindingOut(BindingInput):
    model_config = ConfigDict(from_attributes=True)
    environment_id: UUID


def for_admin(
    db: Session, environment_id: UUID, actor_id: UUID, *, write: bool = False,
) -> tuple[Project, Environment]:
    return inventory.get_environment_scope(
        db, environment_id, actor_id, write=write, permission=Permission.MANAGE_SETTINGS,
    )


def current(db: Session, environment_id: UUID) -> GitHubBinding:
    row = db.get(GitHubBinding, environment_id)
    if row is None:
        raise ApiError(404, "not_found", "GitHub binding not found")
    return row


def save(
    db: Session, environment: Environment, actor_id: UUID, payload: BindingInput,
) -> GitHubBinding:
    values = payload.model_dump() | {"approved_by": actor_id}
    row = db.get(GitHubBinding, environment.id)
    if row is None:
        row = GitHubBinding(
            environment_id=environment.id, org_id=environment.org_id,
            project_id=environment.project_id, **values,
        )
        db.add(row)
    elif all(getattr(row, key) == value for key, value in values.items()):
        return row
    else:
        for key, value in values.items():
            setattr(row, key, value)
    try:
        db.flush()
    except IntegrityError as error:
        if getattr(getattr(error.orig, "diag", None), "constraint_name", None) == (
            "uq_github_bindings_repository_branch"
        ):
            raise ApiError(
                409, "github_binding_conflict", "GitHub branch is already bound",
            ) from None
        raise
    audit.record(
        db, action=audit.Action.GITHUB_BINDING_SAVED, target=audit.Target.ENVIRONMENT,
        org_id=environment.org_id, actor_id=actor_id, target_id=environment.id,
        details={"snapshot_id": payload.baseline_snapshot_id},
    )
    return row
