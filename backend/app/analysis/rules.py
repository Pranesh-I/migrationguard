"""Static PostgreSQL findings reconciled with scoped, cutoff-specific dependency evidence."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import UUID

from app.analysis.operations import (
    MigrationProjection,
    ObjectKey,
    Operation,
    OperationKind,
    StatementLocation,
)
from app.analysis.remediation import remediation_for
from app.api.schemas.dependencies import CoverageStatus, CoverageSummary, DependencyEvidence

RULE_CATALOG_VERSION = "postgresql-v1"


class Severity(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class RuleContext:
    """Additional evidence supplied by the caller after validating a fixture or policy."""

    nonempty_seed_tables: frozenset[ObjectKey] = frozenset()
    incompatible_statements: frozenset[StatementLocation] = frozenset()
    critical_objects: frozenset[ObjectKey] = frozenset()


@dataclass(frozen=True, slots=True)
class CoverageAssessment:
    status: CoverageStatus
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VersionEvidence:
    service_id: UUID
    version: str
    dependencies: tuple[DependencyEvidence, ...]


@dataclass(frozen=True, slots=True)
class Finding:
    rule_id: str
    severity: Severity
    object_key: ObjectKey | None
    original_object: ObjectKey | None
    source: StatementLocation
    reasons: tuple[str, ...]
    coverage: CoverageAssessment
    affected_versions: tuple[VersionEvidence, ...]
    historical_evidence: tuple[VersionEvidence, ...]
    uncertain_evidence: tuple[VersionEvidence, ...]
    remediation: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RuleFindings:
    catalog_version: str
    coverage: CoverageAssessment
    findings: tuple[Finding, ...]


_DESTRUCTIVE = {
    OperationKind.DROP_TABLE, OperationKind.DROP_COLUMN,
    OperationKind.RENAME_TABLE, OperationKind.RENAME_COLUMN,
}
_COLUMN_CHANGES = {
    OperationKind.DROP_COLUMN, OperationKind.RENAME_COLUMN, OperationKind.ALTER_COLUMN_TYPE,
    OperationKind.SET_NOT_NULL, OperationKind.DROP_NOT_NULL, OperationKind.ADD_COLUMN,
}
_TABLE_CHANGES = {OperationKind.DROP_TABLE, OperationKind.RENAME_TABLE}
_SHAPE_KINDS = {"row_shape", "positional_insert"}
_REVIEW_RULES = {
    OperationKind.ALTER_COLUMN_TYPE: "schema.alter_column_type",
    OperationKind.SET_NOT_NULL: "schema.set_not_null",
    OperationKind.DROP_NOT_NULL: "schema.drop_not_null",
    OperationKind.CREATE_INDEX: "schema.create_index",
    OperationKind.DROP_INDEX: "schema.drop_index",
    OperationKind.ADD_CONSTRAINT: "schema.add_constraint",
    OperationKind.DROP_CONSTRAINT: "schema.drop_constraint",
}


def _matches(operation: Operation, item: DependencyEvidence) -> bool:
    if operation.kind in _TABLE_CHANGES:
        return True
    if operation.kind not in _COLUMN_CHANGES:
        return False
    if item.source == "observed" and item.kind in _SHAPE_KINDS:
        return True
    column = operation.original
    return column is not None and column.kind == "column" and item.column_name == column.name


def _group(items: Iterable[DependencyEvidence]) -> tuple[VersionEvidence, ...]:
    groups = defaultdict(dict)
    for item in items:
        # Use the complete evidence identity, including its timestamp or declaration ID.
        groups[item.service_id, item.version][item.model_dump_json()] = item
    return tuple(
        VersionEvidence(service, version, tuple(rows[key] for key in sorted(rows)))
        for (service, version), rows in sorted(groups.items())
    )


def _classify(
    operation: Operation, context: RuleContext, shape_kinds: set[str],
) -> tuple[str, Severity, tuple[str, ...]]:
    kind = operation.kind
    if kind in _DESTRUCTIVE:
        return f"schema.{kind.value}", Severity.HIGH, ("destructive_change",)
    if kind in _REVIEW_RULES:
        if (
            kind in {OperationKind.ALTER_COLUMN_TYPE, OperationKind.SET_NOT_NULL}
            and operation.source in context.incompatible_statements
        ):
            return _REVIEW_RULES[kind], Severity.HIGH, ("confirmed_incompatible",)
        return _REVIEW_RULES[kind], Severity.MEDIUM, ("review_required",)
    if operation.status == "unknown":
        return "schema.unsupported_operation", Severity.MEDIUM, ("unmodeled_change",)
    if kind == OperationKind.ADD_COLUMN:
        column, = operation.columns
        if not column.nullable:
            if not column.has_default and operation.original_table in context.nonempty_seed_tables:
                return (
                    "schema.add_not_null_column", Severity.HIGH, ("nonempty_seed_without_default",),
                )
            return "schema.add_not_null_column", Severity.MEDIUM, ("not_null_added",)
        if shape_kinds:
            return "schema.add_column_shape_dependency", Severity.MEDIUM, tuple(sorted(shape_kinds))
        if column.has_default:
            return "schema.add_column_default", Severity.MEDIUM, ("default_added",)
        return "schema.add_nullable_column", Severity.LOW, ()
    if kind == OperationKind.CREATE_TABLE and not operation.has_expression:
        return "schema.create_table", Severity.LOW, ()
    if operation.has_expression:
        return "schema.custom_expression", Severity.MEDIUM, ("custom_expression",)
    return "schema.unsupported_operation", Severity.MEDIUM, ("unmodeled_change",)


def _finding(
    operation: Operation, by_table: dict[tuple[str, str], list[DependencyEvidence]],
    coverage: CoverageAssessment, context: RuleContext,
) -> Finding:
    table = operation.original_table
    candidates = by_table.get((table.schema, table.name), ()) if table is not None else ()
    matched = [item for item in candidates if _matches(operation, item)]
    coverage_reasons = set(coverage.reasons)
    scope_unknown = operation.status == "unknown" and (
        table is None or (
            operation.kind in _COLUMN_CHANGES and operation.kind != OperationKind.ADD_COLUMN
            and operation.original is None
        )
    )
    current = [item for item in matched if item.status == "current"]
    uncertain = [item for item in matched if item.status == "uncertain"]
    coverage_reasons.update(item.reason or "uncertain_dependency" for item in uncertain)
    if scope_unknown:
        coverage_reasons.add("operation_scope_unknown")
        uncertain.extend(current)
        current = []
    shapes = {
        item.kind for item in current if item.source == "observed" and item.kind in _SHAPE_KINDS
    }
    assessment = CoverageAssessment(
        "UNKNOWN" if coverage.status == "UNKNOWN" or coverage_reasons else "OBSERVED",
        tuple(sorted(coverage_reasons)),
    )
    rule_id, severity, decision_reasons = _classify(operation, context, shapes)
    reasons = set(decision_reasons)
    if operation.reason:
        reasons.add(operation.reason)
    if operation.has_expression:
        reasons.add("custom_expression")
    if operation.kind == OperationKind.ADD_COLUMN:
        reasons.update(shapes)
    return Finding(
        rule_id=rule_id, severity=severity, object_key=operation.target,
        original_object=operation.original, source=operation.source, reasons=tuple(sorted(reasons)),
        coverage=assessment, affected_versions=_group(current),
        historical_evidence=_group(item for item in matched if item.status == "historical"),
        uncertain_evidence=_group(uncertain),
        remediation=remediation_for(operation, shape_dependency=bool(shapes)),
    )


def _finding_order(finding: Finding) -> tuple:
    target = finding.object_key
    return (
        finding.source.file_sequence, finding.source.statement_index, finding.source.start_offset,
        (target.schema or "") if target else "", (target.table or "") if target else "",
        target.kind if target else "", target.name if target else "", finding.rule_id,
    )


def evaluate_rules(
    projection: MigrationProjection, coverage: CoverageSummary,
    evidence: Iterable[DependencyEvidence], *, context: RuleContext = RuleContext(),
) -> RuleFindings:
    """Evaluate an unfiltered, complete set of evidence for the projection's target and cutoff."""
    by_table = defaultdict(list)
    for item in evidence:
        by_table[item.schema_name, item.table_name].append(item)

    base = CoverageAssessment(coverage.status, tuple(sorted(set(coverage.reasons))))
    pairs = [
        (operation, _finding(operation, by_table, base, context))
        for operation in projection.operations if operation.status != "noop"
    ]
    critical_matches = [
        {operation.original, operation.original_table} & context.critical_objects
        if operation.kind in _DESTRUCTIVE and finding.affected_versions else set()
        for operation, finding in pairs
    ]
    # A broad, corroborated change touches at least two explicitly configured critical objects.
    broad = len(set().union(*critical_matches)) >= 2
    findings = [
        replace(
            finding, severity=Severity.CRITICAL,
            reasons=tuple(sorted((*finding.reasons, "multiple_critical_objects"))),
        ) if broad and critical else finding
        for (_, finding), critical in zip(pairs, critical_matches, strict=True)
    ]
    findings.sort(key=_finding_order)
    reasons = set(base.reasons)
    reasons.update(reason for finding in findings for reason in finding.coverage.reasons)
    unknown = base.status == "UNKNOWN" or any(
        finding.coverage.status == "UNKNOWN" for finding in findings
    )
    return RuleFindings(
        RULE_CATALOG_VERSION,
        CoverageAssessment("UNKNOWN" if unknown else "OBSERVED", tuple(sorted(reasons))),
        tuple(findings),
    )
