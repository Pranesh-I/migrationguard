from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.analysis.diff import compare_manifests
from app.analysis.schema import MAX_MANIFEST_BYTES
from app.api.deps import DB, CurrentUser
from app.api.errors import error_responses
from app.api.schemas.common import Page, Paging
from app.api.schemas.snapshots import (
    BaselineResponse,
    BaselineSelection,
    SnapshotDetail,
    SnapshotDiff,
    SnapshotSummary,
)
from app.core.errors import ApiError
from app.core.security import require_browser_mutation
from app.db.models import SchemaSnapshot
from app.domain import inventory, snapshots

router = APIRouter(tags=["snapshots"], responses=error_responses(401, 403, 404, 422))


async def read_manifest(request: Request) -> bytes:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "unsupported_media_type", "Send a JSON schema manifest")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_MANIFEST_BYTES:
            raise ApiError(413, "manifest_too_large", "Schema manifest exceeds the byte limit")
        body.extend(chunk)
    return bytes(body)


@router.post(
    "/environments/{environment_id}/snapshots", status_code=201,
    dependencies=[Depends(require_browser_mutation)], responses=error_responses(409, 413, 415),
    openapi_extra={"requestBody": {
        "required": True,
        "content": {"application/json": {"schema": {"type": "object"}}},
        "description": "Raw PostgreSQL 16 collector manifest JSON, up to 2 MiB",
    }},
)
def import_snapshot(
    environment_id: UUID, user: CurrentUser, db: DB,
    manifest: Annotated[bytes, Depends(read_manifest)],
) -> SnapshotSummary:
    project, environment = inventory.get_environment_scope(db, environment_id, user.id, write=True)
    inventory.require_active(project, environment)
    row = snapshots.import_manifest(db, environment, user.id, manifest)
    return SnapshotSummary.model_validate(row)


@router.get("/environments/{environment_id}/snapshots")
def list_snapshots(
    environment_id: UUID, user: CurrentUser, db: DB, paging: Paging,
) -> Page[SnapshotSummary]:
    _, environment = inventory.get_environment_scope(db, environment_id, user.id)
    rows, cursor = inventory.page(
        db, snapshots.for_environment(environment), SchemaSnapshot, paging.limit, paging.cursor,
    )
    return Page[SnapshotSummary](
        items=[SnapshotSummary.model_validate(row) for row in rows], next_cursor=cursor,
    )


@router.get("/snapshots/{snapshot_id}")
def read_snapshot(snapshot_id: UUID, user: CurrentUser, db: DB) -> SnapshotDetail:
    return SnapshotDetail.model_validate(snapshots.get_snapshot(db, snapshot_id, user.id))


@router.get("/snapshots/{snapshot_id}/diff")
def diff_snapshots(
    snapshot_id: UUID, to: Annotated[UUID, Query()], user: CurrentUser, db: DB,
) -> SnapshotDiff:
    baseline = snapshots.get_snapshot(db, snapshot_id, user.id)
    candidate = snapshots.get_comparison_snapshot(db, baseline, to)
    changes = compare_manifests(baseline.manifest, candidate.manifest)
    return SnapshotDiff(baseline_id=baseline.id, candidate_id=candidate.id, changes=changes)


@router.post(
    "/environments/{environment_id}/baseline", dependencies=[Depends(require_browser_mutation)],
    responses=error_responses(409),
)
def select_baseline(
    environment_id: UUID, body: BaselineSelection, user: CurrentUser, db: DB,
) -> BaselineResponse:
    project, environment = inventory.get_environment_scope(db, environment_id, user.id, write=True)
    inventory.require_active(project, environment)
    row = snapshots.select_baseline(db, environment, body.snapshot_id, user.id)
    return BaselineResponse(environment_id=environment.id, baseline_snapshot_id=row.id)
