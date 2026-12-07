"""Apply the Analysis verdict policy to rule findings and rehearsal evidence."""

from dataclasses import dataclass
from enum import StrEnum

from app.analysis.rules import CoverageAssessment, RuleFindings, Severity


class RehearsalStatus(StrEnum):
    """FAILED represents a deterministic SQL or invariant failure; ERROR is an execution error."""

    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"


class Verdict(StrEnum):
    PASS = "PASS"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


@dataclass(frozen=True, slots=True)
class VerdictResult:
    max_severity: Severity
    coverage: CoverageAssessment
    rehearsal: RehearsalStatus
    verdict: Verdict
    reasons: tuple[str, ...]


_SEVERITY_RANK = {Severity.LOW: 0, Severity.MEDIUM: 1, Severity.HIGH: 2, Severity.CRITICAL: 3}


def evaluate_verdict(
    rules: RuleFindings,
    *,
    baseline_matches: bool,
    projection_complete: bool,
    rehearsal: RehearsalStatus = RehearsalStatus.SKIPPED,
) -> VerdictResult:
    """Decide a report verdict. In v1 every PASS requires a successful rehearsal."""
    severity = max(
        (finding.severity for finding in rules.findings),
        key=_SEVERITY_RANK.__getitem__,
        default=Severity.LOW,
    )
    block = []
    review = []
    if severity in (Severity.HIGH, Severity.CRITICAL):
        block.append("high_or_critical_severity")
    elif severity == Severity.MEDIUM:
        review.append("medium_severity")
    if rehearsal == RehearsalStatus.FAILED:
        block.append("rehearsal_failed")
    elif rehearsal == RehearsalStatus.ERROR:
        review.append("rehearsal_error")
    elif rehearsal == RehearsalStatus.SKIPPED:
        review.append("rehearsal_skipped")
    if rules.coverage.status == "UNKNOWN":
        review.append("unknown_coverage")
    if not baseline_matches:
        review.append("baseline_mismatch")
    if not projection_complete:
        review.append("unsupported_change")

    if block:
        return VerdictResult(
            severity, rules.coverage, rehearsal, Verdict.BLOCK, tuple(block + review),
        )
    if review:
        return VerdictResult(severity, rules.coverage, rehearsal, Verdict.REVIEW, tuple(review))
    return VerdictResult(severity, rules.coverage, rehearsal, Verdict.PASS, ())
