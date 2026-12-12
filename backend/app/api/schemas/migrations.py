from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.api.schemas.common import BodyUUID, Input, Output, UtcTimestamp
from app.db.models.migration import MAX_MIGRATION_FILES


class MigrationFileInput(Input):
    path: str
    sql: str


class MigrationUpload(Input):
    source: Literal["upload"] = "upload"
    recipe_id: BodyUUID | None = None
    files: Annotated[list[MigrationFileInput], Field(min_length=1, max_length=MAX_MIGRATION_FILES)]


class MigrationSummary(Output):
    id: UUID
    org_id: UUID
    project_id: UUID
    environment_id: UUID
    submitted_by: UUID
    source: Literal["upload", "github"]
    recipe_id: UUID | None
    sha256: str
    file_count: int
    created_at: UtcTimestamp


class StoredMigrationFile(Output):
    sequence: int
    path: str
    sql: str = Field(validation_alias="sql_text")
    sha256: str


class MigrationDetail(MigrationSummary):
    files: list[StoredMigrationFile]
