from collections import Counter
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from app.api.schemas.common import Input, Output, UtcTimestamp

MAX_BATCH_BYTES = 256 * 1024
ObservationCount = Annotated[int, Field(ge=1, le=1_000_000)]
CoverageCount = Annotated[int, Field(ge=0, le=1_000_000)]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=63)]
Column = Annotated[str, StringConstraints(max_length=63)]
Version = Annotated[
    str, StringConstraints(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$"),
]
Gap = Literal[
    "ambiguous_column", "resolution_error", "template_too_large", "too_many_dependencies",
    "unknown_column", "unknown_qualifier", "unknown_relation", "unparseable_template",
    "unproven_search_path", "unsupported_relation", "unsupported_scope",
]


class QueryObservation(Input):
    schema_name: Identifier = Field(alias="schema")
    table: Identifier
    column: Column
    kind: Literal["column", "relation", "row_shape", "positional_insert"]
    operation: Literal["SELECT", "INSERT", "UPDATE", "DELETE"]
    observed_at: UtcTimestamp
    count: ObservationCount

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if (self.kind == "column") != bool(self.column):
            raise ValueError("Only column evidence has a column name")
        if self.kind == "positional_insert" and self.operation != "INSERT":
            raise ValueError("Positional insert evidence requires an INSERT operation")
        return self


class QueryCoverage(Input):
    seen: CoverageCount
    unresolved: CoverageCount
    dropped: CoverageCount
    gaps: dict[Gap, ObservationCount] | None = None

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if self.unresolved > self.seen:
            raise ValueError("Unresolved must not exceed seen")
        if self.gaps is not None and sum(self.gaps.values()) != self.unresolved:
            raise ValueError("Gap counts must equal unresolved")
        return self


class QueryBatch(Input):
    batch_id: UUID
    sent_at: UtcTimestamp
    version: Version
    snapshot_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    observations: Annotated[list[QueryObservation], Field(max_length=256)]
    coverage: QueryCoverage

    @model_validator(mode="after")
    def validate_observation_counts(self) -> Self:
        resolved = self.coverage.seen - self.coverage.unresolved
        counts = Counter()
        for item in self.observations:
            dependency = (item.schema_name, item.table, item.column, item.kind, item.operation)
            counts[dependency] += item.count
        if any(count > resolved for count in counts.values()):
            raise ValueError("An observed dependency cannot exceed resolved executions")
        return self


class QueryBatchReceipt(Output):
    batch_id: UUID
    duplicate: bool
    snapshot_matches_baseline: bool
