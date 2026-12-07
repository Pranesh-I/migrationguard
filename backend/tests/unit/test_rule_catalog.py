from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.analysis.operations import ObjectKey
from app.analysis.parser import project_migration
from app.analysis.rules import RuleContext, Severity, evaluate_rules
from app.api.schemas.dependencies import CoverageSummary, DeclaredEvidence, ObservedDependency
from tests.unit.test_migration_parser import _file
from tests.unit.test_migration_parser import baseline as baseline

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
TABLE = ObjectKey("public", "users", "table", "users")
EMAIL = ObjectKey("public", "users", "column", "email")
USER = UUID(int=1)
ORDER = UUID(int=2)
PAYMENT = UUID(int=3)


def _coverage(*reasons):
    return CoverageSummary(
        status="UNKNOWN" if reasons else "OBSERVED", reasons=list(reasons), versions=[],
    )


def _observed(service, version, column=None, **changes):
    return ObservedDependency.model_validate({
        "service_id": service, "version": version, "schema_name": "public", "table_name": "users",
        "column_name": column, "operation": "SELECT",
        "kind": "relation" if column is None else "column",
        "snapshot_sha256": "a" * 64, "first_observed_at": NOW - timedelta(minutes=10),
        "last_observed_at": NOW - timedelta(minutes=1), "count": 2, "status": "current",
        "reason": None,
    } | changes)


@pytest.fixture
def shopsphere_evidence():
    return (
        _observed(USER, "user-v1", "email"),
        _observed(ORDER, "order-v1", "email"),
        _observed(PAYMENT, "payment-v1", "id"),
        _observed(PAYMENT, "payment-v1"),
        _observed(PAYMENT, "payment-v1", "email", schema_name="Archive", table_name="Users"),
    )


@pytest.mark.parametrize(("statement", "rule_id"), [
    ("DROP COLUMN email", "schema.drop_column"),
    ("RENAME COLUMN email TO email_address", "schema.rename_column"),
])
def test_shopsphere_column_changes_keep_high_severity_and_only_matching_versions(
    baseline, shopsphere_evidence, statement, rule_id,
):
    projection = project_migration([_file(f"ALTER TABLE public.users {statement};")], baseline)
    for coverage in (_coverage(), _coverage("stale_heartbeat")):
        result = evaluate_rules(projection, coverage, shopsphere_evidence)
        finding, = result.findings
        assert finding.rule_id == rule_id and finding.severity == Severity.HIGH
        assert finding.coverage.status == coverage.status
        assert finding.coverage.reasons == tuple(coverage.reasons)
        assert finding.original_object == EMAIL
        assert [(row.service_id, row.version) for row in finding.affected_versions] == [
            (USER, "user-v1"), (ORDER, "order-v1"),
        ]
        assert all(row.dependencies[0].count == 2 for row in finding.affected_versions)
        assert any("rollback window" in step for step in finding.remediation)
        assert any("backfill" in step.lower() for step in finding.remediation)

    no_evidence, = evaluate_rules(projection, _coverage("missing_inventory"), ()).findings
    assert no_evidence.severity == Severity.HIGH and no_evidence.affected_versions == ()
    assert no_evidence.coverage.status == "UNKNOWN"


@pytest.mark.parametrize(("kind", "operation"), [
    ("row_shape", "SELECT"), ("positional_insert", "INSERT"),
])
def test_shape_review_uses_original_table_after_rename(baseline, kind, operation):
    projection = project_migration([_file(
        'ALTER TABLE public.users RENAME TO "People";'
        ' ALTER TABLE public."People" ADD COLUMN nickname text;',
    )], baseline)
    matches = _observed(USER, "user-v1", kind=kind, operation=operation)
    count_star = _observed(PAYMENT, "payment-v1")
    _, addition = evaluate_rules(projection, _coverage(), [matches, count_star]).findings
    assert addition.object_key.table == "People"
    assert addition.rule_id == "schema.add_column_shape_dependency"
    assert addition.severity == Severity.MEDIUM and addition.reasons == (kind,)
    assert [row.service_id for row in addition.affected_versions] == [USER]
    assert any("explicitly" in step for step in addition.remediation)

    _, low = evaluate_rules(projection, _coverage(), [count_star]).findings
    assert low.severity == Severity.LOW and low.affected_versions == ()


def test_current_declarations_historical_and_uncertain_evidence_keep_their_roles(baseline):
    projection = project_migration([_file("ALTER TABLE public.users DROP COLUMN email;")], baseline)
    declared = DeclaredEvidence(
        id=UUID(int=100), service_id=USER, version="user-v1", schema_name="public",
        table_name="users", column_name="email", declared_by=UUID(int=101),
        created_at=NOW, expires_at=NOW + timedelta(days=1), provenance="Reviewed query inventory",
        status="current", reason=None,
    )
    old = _observed(ORDER, "order-v0", "email", status="historical", reason="retired_version")
    stale = _observed(
        PAYMENT, "payment-v1", "email", status="uncertain", reason="snapshot_mismatch",
    )
    result = evaluate_rules(projection, _coverage(), [declared, old, stale, declared])
    finding, = result.findings
    current, = finding.affected_versions
    assert current.service_id == USER and current.dependencies == (declared,)
    assert current.dependencies[0].provenance == "Reviewed query inventory"
    assert finding.historical_evidence[0].version == "order-v0"
    assert finding.uncertain_evidence[0].service_id == PAYMENT
    assert finding.coverage.reasons == result.coverage.reasons == ("snapshot_mismatch",)
    assert result.coverage.status == "UNKNOWN"


@pytest.mark.parametrize(("statement", "severity", "reason"), [
    ("ALTER TABLE public.users ADD COLUMN nickname text;", Severity.LOW, None),
    ("CREATE TABLE public.notes (id bigint NOT NULL);", Severity.LOW, None),
    ("ALTER TABLE public.users ADD COLUMN nick text DEFAULT 'friend';",
     Severity.MEDIUM, "default_added"),
    ("ALTER TABLE public.users ADD COLUMN nick text NOT NULL;", Severity.MEDIUM, "not_null_added"),
    ("ALTER TABLE public.users ALTER COLUMN email SET NOT NULL;",
     Severity.MEDIUM, "review_required"),
    ("ALTER TABLE public.users ALTER COLUMN email TYPE bytea USING convert_to(email, 'UTF8');",
     Severity.MEDIUM, "custom_expression"),
    ("CREATE INDEX idx ON public.users (email);", Severity.MEDIUM, "index_unmodeled"),
    ("ALTER TABLE public.users ADD CONSTRAINT uc UNIQUE (email);",
     Severity.MEDIUM, "constraint_unmodeled"),
    ("ALTER TABLE public.users DROP COLUMN email CASCADE;", Severity.HIGH, "cascade"),
    ("CREATE VIEW public.directory AS SELECT id FROM public.users;",
     Severity.MEDIUM, "unsupported_view"),
])
def test_initial_rule_matrix(baseline, statement, severity, reason):
    projection = project_migration([_file(statement)], baseline)
    finding, = evaluate_rules(projection, _coverage(), ()).findings
    assert finding.severity == severity
    if reason:
        assert reason in finding.reasons


def test_confirmed_incompatibilities_and_nonempty_seed_raise_severity(baseline):
    projection = project_migration([_file(
        "ALTER TABLE public.users ADD COLUMN nick text NOT NULL;"
        " ALTER TABLE public.users ALTER COLUMN email TYPE bytea;"
        " ALTER TABLE public.users ALTER COLUMN email SET NOT NULL;",
    )], baseline)
    context = RuleContext(
        nonempty_seed_tables=frozenset({TABLE}),
        incompatible_statements=frozenset(item.source for item in projection.operations[1:]),
    )
    results = evaluate_rules(projection, _coverage(), (), context=context)
    assert [finding.severity for finding in results.findings] == [Severity.HIGH] * 3
    assert results.findings[0].reasons == ("nonempty_seed_without_default",)
    assert results.findings[1].reasons == results.findings[2].reasons == ("confirmed_incompatible",)


def test_multiple_critical_objects_escalate_only_with_matching_evidence(
    baseline, shopsphere_evidence,
):
    projection = project_migration([_file(
        "ALTER TABLE public.users DROP COLUMN email;"
        " ALTER TABLE public.users RENAME COLUMN id TO uid;"
    )], baseline)
    context = RuleContext(critical_objects=frozenset({
        EMAIL, ObjectKey("public", "users", "column", "id"),
    }))
    result = evaluate_rules(projection, _coverage(), shopsphere_evidence, context=context)
    assert [row.severity for row in result.findings] == [Severity.CRITICAL, Severity.CRITICAL]
    assert result == evaluate_rules(
        projection, _coverage(), reversed(shopsphere_evidence), context=context,
    )
    single = evaluate_rules(projection, _coverage(), shopsphere_evidence[:2], context=context)
    assert [row.severity for row in single.findings] == [Severity.HIGH, Severity.HIGH]


def test_table_drop_matches_relation_wide_evidence_and_guarded_noop_is_omitted(
    baseline, shopsphere_evidence,
):
    projection = project_migration([_file(
        "DROP TABLE IF EXISTS public.absent; DROP TABLE public.users;",
    )], baseline)
    finding, = evaluate_rules(projection, _coverage(), shopsphere_evidence).findings
    assert finding.source.statement_index == 2
    assert finding.severity == Severity.HIGH
    assert [row.service_id for row in finding.affected_versions] == [USER, ORDER, PAYMENT]


def test_unresolved_destructive_target_keeps_shape_evidence_uncertain(baseline):
    migration = _file("ALTER TABLE public.users DROP COLUMN absent;")
    projection = project_migration([migration], baseline)
    shape = _observed(USER, "user-v1", kind="row_shape")
    finding, = evaluate_rules(projection, _coverage(), [shape]).findings
    assert finding.severity == Severity.HIGH
    assert finding.coverage.reasons == ("operation_scope_unknown",)
    assert finding.affected_versions == ()
    assert finding.uncertain_evidence[0].dependencies == (shape,)
