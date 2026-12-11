"""Load immutable analysis inputs and assemble a report candidate without ORM objects."""

import json
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.operations import MigrationProjection
from app.analysis.parser import project_migration
from app.analysis.rules import RULE_CATALOG_VERSION, RuleFindings, evaluate_rules
from app.analysis.verdict import RehearsalStatus, Verdict, VerdictResult, evaluate_verdict
from app.api.schemas.dependencies import DependencyExplorer
from app.db.models import AnalysisEvidenceSnapshot, AnalysisJob, Migration, SchemaSnapshot
from app.domain.migrations import list_files
from app.jobs.submit import ENGINE_VERSION


class InvalidAnalysisInputs(ValueError):
    """The immutable inputs cannot be interpreted by the installed analyzer."""


@dataclass(frozen=True, slots=True)
class SourceFile:
    sequence: int
    path: str
    sql_text: str
    sha256: str


@dataclass(frozen=True, slots=True)
class FixtureRevision:
    recipe_id: UUID
    recipe_key: str
    sha256: str


@dataclass(frozen=True, slots=True)
class FrozenInputs:
    files: tuple[SourceFile, ...]
    baseline: dict
    evidence: DependencyExplorer
    baseline_matches: bool
    fixture: FixtureRevision | None


@dataclass(frozen=True, slots=True)
class StaticResult:
    format_version: int
    baseline_matches: bool
    projection_complete: bool
    rehearsal_required: bool
    rules: RuleFindings
    decision: VerdictResult


class RehearsalRunner(Protocol):
    def rehearse(self, inputs: FrozenInputs) -> RehearsalStatus | None:
        """Return a result, or None if rehearsal is still pending."""
        ...


_RESULT = TypeAdapter(StaticResult)


def load_inputs(db: Session, job_id: UUID) -> FrozenInputs:
    frozen = db.scalar(
        select(AnalysisEvidenceSnapshot)
        .join(AnalysisJob, AnalysisJob.evidence_snapshot_id == AnalysisEvidenceSnapshot.id)
        .where(AnalysisJob.id == job_id)
    )
    if frozen is None or frozen.rules_version != RULE_CATALOG_VERSION:
        raise InvalidAnalysisInputs("Missing or unsupported rule catalog")
    if frozen.engine_version != ENGINE_VERSION or frozen.evidence.get("format_version") != 1:
        raise InvalidAnalysisInputs("Unsupported analysis input format")
    migration = db.get(Migration, frozen.migration_id)
    baseline = db.get(SchemaSnapshot, frozen.baseline_id)
    if migration is None or baseline is None:
        raise InvalidAnalysisInputs("Missing migration or baseline")
    try:
        evidence = DependencyExplorer.model_validate_json(
            json.dumps(frozen.evidence | {"next_cursor": None}),
        )
        raw_fixture = frozen.evidence.get("fixture_revision")
        fixture = (
            FixtureRevision(UUID(raw_fixture["recipe_id"]), raw_fixture["recipe_key"],
                            frozen.fixture_sha256)
            if raw_fixture is not None and frozen.fixture_sha256 is not None else None
        )
    except (ValidationError, ValueError, TypeError, KeyError, AttributeError):
        raise InvalidAnalysisInputs("Malformed frozen evidence") from None
    if evidence.baseline_snapshot_id != baseline.id or evidence.evidence_as_of != frozen.cutoff_at:
        raise InvalidAnalysisInputs("Frozen evidence does not identify the pinned snapshot")
    files = tuple(
        SourceFile(row.sequence, row.path, row.sql_text, row.sha256)
        for row in list_files(db, migration)
    )
    if len(files) != migration.file_count:
        raise InvalidAnalysisInputs("Frozen migration is incomplete")
    return FrozenInputs(
        files, baseline.manifest, evidence,
        evidence.baseline_sha256 == baseline.sha256, fixture,
    )


def parse_inputs(inputs: FrozenInputs) -> MigrationProjection:
    # The snapshot has no verified search_path. The parser handles unresolved names conservatively.
    try:
        return project_migration(inputs.files, inputs.baseline)
    except (ValueError, KeyError, TypeError):
        raise InvalidAnalysisInputs("Malformed migration inputs") from None


def evaluate_static(
    inputs: FrozenInputs, projection: MigrationProjection, runner: RehearsalRunner | None = None,
) -> StaticResult:
    rules = evaluate_rules(projection, inputs.evidence.coverage, inputs.evidence.items)
    decision = evaluate_verdict(
        rules, baseline_matches=inputs.baseline_matches, projection_complete=projection.complete,
    )
    required = (
        decision.verdict != Verdict.BLOCK and inputs.baseline_matches and projection.complete
    )
    result = StaticResult(
        1, inputs.baseline_matches, projection.complete, required, rules, decision,
    )
    if required and inputs.fixture is not None and runner is not None:
        status = runner.rehearse(inputs)
        if status is not None and status != RehearsalStatus.SKIPPED:
            return with_rehearsal(result, status)
    return result


def with_rehearsal(result: StaticResult, status: RehearsalStatus) -> StaticResult:
    decision = evaluate_verdict(
        result.rules, baseline_matches=result.baseline_matches,
        projection_complete=result.projection_complete, rehearsal=status,
    )
    return replace(result, decision=decision, rehearsal_required=False)


def serialize_result(result: StaticResult) -> dict:
    return _RESULT.dump_python(result, mode="json")


def deserialize_result(document: dict | None) -> StaticResult:
    result = _RESULT.validate_json(json.dumps(document))
    if result.format_version != 1:
        raise InvalidAnalysisInputs("Unsupported static result format")
    return result
