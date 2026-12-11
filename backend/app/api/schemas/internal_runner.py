"""Bounded wire formats for the internal rehearsal broker."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.analysis.diff import ObjectType, Operation
from app.analysis.executable import PROFILE
from app.api.schemas.common import BodyUUID, Input, Output, UtcTimestamp

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ExecutionStatus = Literal["PASSED", "FAILED", "ERROR"]
Invariant = Literal["schema_matches", "fixture_integrity", "row_count_preserved"]

ResultCode = Literal[
    "baseline_mismatch", "invalid_lease", "guest_error", "wall_timeout",
    "sql_error", "lock_timeout", "statement_timeout", "invariant_failed",
    "retryable_infrastructure",
]
CatalogIdentifier = Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z_0-9]{0,62}$")]
MAX_REHEARSAL_CHANGES = 10

MAX_RESULT_BYTES = 4096
MAX_LEASE_BYTES = 4 * 1024 * 1024


class IssuedCredential(Output):
    id: UUID
    environment_id: UUID
    token: str


class LeaseFile(Output):
    sequence: int
    path: str
    sha256: Digest
    sql_text: str


class SandboxLease(Output):
    sandbox_run_id: UUID
    lease_id: UUID
    job_id: UUID
    environment_id: UUID
    attempt: int
    expires_at: UtcTimestamp
    profile: str
    image_digest: str
    fixture_key: str
    bootstrap_sha256: Digest
    baseline_sha256: Digest
    baseline: dict
    files: list[LeaseFile]


class RehearsalSchemaChange(Input):
    schema_name: CatalogIdentifier | None = None
    table: CatalogIdentifier | None = None
    name: CatalogIdentifier | None = None
    new_name: CatalogIdentifier | None = None
    object_type: ObjectType
    operation: Operation


class RehearsalSchemaDiff(Input):
    total_changes: Annotated[int, Field(ge=0)]
    changes: Annotated[list[RehearsalSchemaChange], Field(max_length=MAX_REHEARSAL_CHANGES)]


class RehearsalOutcome(Input):
    status: ExecutionStatus
    error_code: ResultCode | None = None
    file_sequence: Annotated[int, Field(ge=1, le=PROFILE.max_files)] | None = None
    statement_index: Annotated[int, Field(ge=1, le=PROFILE.max_statements)] | None = None
    sqlstate: Annotated[str, StringConstraints(pattern=r"^[0-9A-Z]{5}$")] | None = None
    baseline_schema_sha256: Digest | None = None
    final_schema_sha256: Digest | None = None
    schema_diff: RehearsalSchemaDiff | None = None
    invariants: dict[Invariant, bool] = Field(default_factory=dict)


class SandboxResult(RehearsalOutcome):
    duration_ms: Annotated[int, Field(ge=0, le=PROFILE.wall_timeout_seconds * 1000)]


class ResultSubmission(Input):
    job_id: BodyUUID
    attempt: Annotated[int, Field(gt=0, le=2**31 - 1)]
    lease_id: BodyUUID
    result: SandboxResult


class ResultReceipt(Output):
    result_sha256: Digest
