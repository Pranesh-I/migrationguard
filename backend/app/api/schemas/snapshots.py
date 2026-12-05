from typing import Literal
from uuid import UUID

from app.api.schemas.common import BodyUUID, Input, Output, UtcTimestamp


class SnapshotSummary(Output):
    id: UUID
    org_id: UUID
    project_id: UUID
    environment_id: UUID
    imported_by: UUID
    target_key: str
    source: Literal["collector"]
    sha256: str
    created_at: UtcTimestamp


class SnapshotDetail(SnapshotSummary):
    manifest: dict[str, object]


class BaselineSelection(Input):
    snapshot_id: BodyUUID


class BaselineResponse(Output):
    environment_id: UUID
    baseline_snapshot_id: UUID
