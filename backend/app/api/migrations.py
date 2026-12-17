from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.request_body import bounded_json
from app.api.schemas.common import Page, Paging
from app.api.schemas.migrations import (
    MigrationDetail,
    MigrationSummary,
    MigrationUpload,
    StoredMigrationFile,
)
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.db.models import Migration
from app.domain import inventory, migrations
from app.domain.policy import Permission

router = APIRouter(tags=["migrations"], responses=error_responses(401, 403, 404, 422))


def _upload_schema() -> dict:
    schema = MigrationUpload.model_json_schema()
    schema["properties"]["files"]["items"] = schema.pop("$defs")["MigrationFileInput"]
    return schema


async def read_upload(request: Request) -> MigrationUpload:
    raw = await bounded_json(
        request,
        limit=2 * 1024 * 1024,
        expected="Send a JSON migration bundle",
        too_large="migration_too_large",
        limit_message="Migration request exceeds the byte limit",
    )
    try:
        return MigrationUpload.model_validate_json(raw)
    except ValidationError:
        raise ApiError(
            422,
            "invalid_migration",
            "Expected an ordered bundle of UTF-8 SQL files",
        ) from None


@router.post(
    "/environments/{environment_id}/migrations",
    status_code=201,
    dependencies=[Depends(require_browser_mutation)],
    responses=error_responses(409, 413, 415),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": _upload_schema()}},
        }
    },
)
def upload_migration(
    environment_id: UUID,
    request: Request,
    user: CurrentUser,
    db: DB,
    body: Annotated[MigrationUpload, Depends(read_upload)],
) -> MigrationSummary:
    project, environment = inventory.get_environment_scope(
        db,
        environment_id,
        user.id,
        write=True,
        permission=Permission.ANALYZE,
    )
    inventory.require_active(project, environment)
    row = migrations.store_bundle(
        db,
        environment,
        user.id,
        source=body.source,
        recipe_id=body.recipe_id,
        files=[(file.path, file.sql) for file in body.files],
        max_sql_bytes=request.app.state.settings.max_sql_bytes,
    )
    return MigrationSummary.model_validate(row)


@router.get("/environments/{environment_id}/migrations")
def list_migrations(
    environment_id: UUID,
    user: CurrentUser,
    db: DB,
    paging: Paging,
) -> Page[MigrationSummary]:
    _, environment = inventory.get_environment_scope(db, environment_id, user.id)
    rows, cursor = inventory.page(
        db,
        migrations.for_environment(environment),
        Migration,
        paging.limit,
        paging.cursor,
    )
    return Page[MigrationSummary](
        items=[MigrationSummary.model_validate(row) for row in rows],
        next_cursor=cursor,
    )


@router.get("/migrations/{migration_id}")
def read_migration(migration_id: UUID, user: CurrentUser, db: DB) -> MigrationDetail:
    row = migrations.get_bundle(db, migration_id, user.id)
    if row.inputs_expired_at is not None:
        raise ApiError(410, "inputs_expired", "Submitted SQL expired; its hashes remain in history")
    return MigrationDetail(
        **MigrationSummary.model_validate(row).model_dump(),
        files=[StoredMigrationFile.model_validate(file) for file in migrations.list_files(db, row)],
    )
