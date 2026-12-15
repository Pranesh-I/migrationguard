import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from app.analysis.parser import project_migration
from app.analysis.rules import CoverageAssessment, Severity, evaluate_rules
from app.analysis.verdict import RehearsalStatus, Verdict, evaluate_verdict
from app.api.schemas.dependencies import CoverageSummary
from tests.unit.test_migration_parser import _file
from tests.unit.test_migration_parser import baseline as baseline

pytestmark = pytest.mark.unit

ADD_COLUMN = "ALTER TABLE public.users ADD COLUMN nickname text;"
DROP_COLUMN = "ALTER TABLE public.users DROP COLUMN email;"


def _analyze(statement, baseline, coverage=None):
    projection = project_migration([_file(statement)], baseline)
    summary = coverage or CoverageSummary(status="OBSERVED", reasons=[], versions=[])
    return projection, evaluate_rules(projection, summary, ())


@pytest.mark.parametrize(("rehearsal", "expected"), [
    (RehearsalStatus.PASSED, (Verdict.PASS, Verdict.REVIEW, Verdict.BLOCK, Verdict.BLOCK)),
    (RehearsalStatus.FAILED, (Verdict.BLOCK,) * 4),
    (RehearsalStatus.SKIPPED, (Verdict.REVIEW, Verdict.REVIEW, Verdict.BLOCK, Verdict.BLOCK)),
    (RehearsalStatus.ERROR, (Verdict.REVIEW, Verdict.REVIEW, Verdict.BLOCK, Verdict.BLOCK)),
])
@pytest.mark.parametrize(("index", "severity"), list(enumerate(Severity)))
def test_verdict_rule_matrix(baseline, index, severity, rehearsal, expected):
    projection, rules = _analyze(ADD_COLUMN, baseline)
    low, = rules.findings
    rules = replace(rules, findings=(replace(low, severity=severity), low))

    result = evaluate_verdict(
        rules, baseline_matches=True, projection_complete=projection.complete, rehearsal=rehearsal,
    )

    assert result.max_severity == severity
    assert result.coverage == rules.coverage
    assert result.rehearsal == rehearsal
    assert result.verdict == expected[index]


@pytest.mark.parametrize(("unobserved", "baseline_matches", "projection_complete", "reason"), [
    (True, True, True, "unknown_coverage"),
    (False, False, True, "baseline_mismatch"),
    (False, True, False, "unsupported_change"),
])
def test_each_review_condition_prevents_a_low_pass(
    baseline, unobserved, baseline_matches, projection_complete, reason,
):
    _, rules = _analyze(ADD_COLUMN, baseline)
    if unobserved:
        rules = replace(rules, coverage=CoverageAssessment("UNKNOWN", ("stale_heartbeat",)))
    result = evaluate_verdict(
        rules, baseline_matches=baseline_matches, projection_complete=projection_complete,
        rehearsal=RehearsalStatus.PASSED,
    )
    assert result.verdict == Verdict.REVIEW
    assert result.reasons == (reason,)


def test_no_findings_still_require_a_successful_rehearsal(baseline):
    projection, rules = _analyze(
        "ALTER TABLE public.users ADD COLUMN IF NOT EXISTS email text;", baseline,
    )
    assert projection.complete and not rules.findings

    result = evaluate_verdict(rules, baseline_matches=True, projection_complete=projection.complete)

    assert result.max_severity == Severity.LOW
    assert result.verdict == Verdict.REVIEW
    assert result.rehearsal == RehearsalStatus.SKIPPED


def test_block_precedence_retains_all_review_reasons(baseline):
    _, rules = _analyze(DROP_COLUMN, baseline)
    rules = replace(rules, coverage=CoverageAssessment("UNKNOWN", ("stale_heartbeat",)))
    result = evaluate_verdict(
        rules, baseline_matches=False, projection_complete=False,
        rehearsal=RehearsalStatus.FAILED,
    )
    assert result.verdict == Verdict.BLOCK
    assert result.reasons == (
        "high_or_critical_severity", "rehearsal_failed", "unknown_coverage",
        "baseline_mismatch", "unsupported_change",
    )


def test_verdict_report_matches_golden_json(baseline):
    low_projection, low = _analyze(ADD_COLUMN, baseline)
    unknown = CoverageSummary(status="UNKNOWN", reasons=["stale_heartbeat"], versions=[])
    high_projection, high = _analyze(DROP_COLUMN, baseline, unknown)
    cases = {
        "nullable_column_passed": evaluate_verdict(
            low, baseline_matches=True, projection_complete=low_projection.complete,
            rehearsal=RehearsalStatus.PASSED,
        ),
        "nullable_column_missing_rehearsal": evaluate_verdict(
            low, baseline_matches=True, projection_complete=low_projection.complete,
        ),
        "nullable_column_failed_rehearsal": evaluate_verdict(
            low, baseline_matches=True, projection_complete=low_projection.complete,
            rehearsal=RehearsalStatus.FAILED,
        ),
        "drop_column_passed_with_unknown_coverage": evaluate_verdict(
            high, baseline_matches=True, projection_complete=high_projection.complete,
            rehearsal=RehearsalStatus.PASSED,
        ),
    }
    golden = Path(__file__).with_name("fixtures") / "verdicts.json"
    actual = json.dumps({name: asdict(result) for name, result in cases.items()}, indent=2)
    assert actual + "\n" == golden.read_text(encoding="utf-8")
