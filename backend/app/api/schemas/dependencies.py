from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.analysis.schema import Identifier as ObjectName
from app.api.schemas.common import BodyUUID, Input, Output, Page, UtcTimestamp
from app.api.schemas.telemetry import Version as VersionName

Provenance = Annotated[
    str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]
CoverageStatus = Literal["OBSERVED", "UNKNOWN"]
CoverageReason = Literal[
    "missing_inventory", "missing_baseline", "missing_heartbeat", "stale_heartbeat",
    "snapshot_mismatch", "unresolved_queries", "dropped_queries", "cutoff_overlap",
]
EvidenceStatus = Literal["current", "historical", "uncertain"]


class DeclarationInput(Input):
    service_id: BodyUUID
    version: VersionName
    schema_name: ObjectName = Field(alias="schema")
    table_name: ObjectName = Field(alias="table")
    column_name: ObjectName | None = Field(default=None, alias="column")
    expires_at: Annotated[UtcTimestamp, Field(strict=False)]
    provenance: Provenance


class DeclarationOut(Output):
    id: UUID
    service_id: UUID
    version: str
    schema_name: str
    table_name: str
    column_name: str | None
    declared_by: UUID
    created_at: UtcTimestamp
    expires_at: UtcTimestamp
    provenance: str


class VersionCoverage(Output):
    service_id: UUID
    version: str
    active_since: UtcTimestamp | None
    status: CoverageStatus
    reasons: list[CoverageReason]
    last_heartbeat_at: UtcTimestamp | None
    seen: int
    unresolved: int
    dropped: int


class CoverageSummary(Output):
    status: CoverageStatus
    reasons: list[CoverageReason]
    versions: list[VersionCoverage]


class ObservedDependency(Output):
    source: Literal["observed"] = "observed"
    service_id: UUID
    version: str
    schema_name: str
    table_name: str
    column_name: str | None
    status: EvidenceStatus
    reason: str | None
    operation: str
    kind: str
    snapshot_sha256: str
    first_observed_at: UtcTimestamp
    last_observed_at: UtcTimestamp | None
    count: int | None


class DeclaredEvidence(DeclarationOut):
    source: Literal["declared"] = "declared"
    status: EvidenceStatus
    reason: str | None


DependencyEvidence = Annotated[ObservedDependency | DeclaredEvidence, Field(discriminator="source")]


class DependencyExplorer(Page[DependencyEvidence]):
    evidence_as_of: UtcTimestamp
    baseline_snapshot_id: UUID | None
    baseline_sha256: str | None
    window_started_at: UtcTimestamp
    coverage: CoverageSummary
