"""Persist the final report and findings atomically with the job's fenced completion."""

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.analysis.rules import Severity
from app.db.models import AnalysisFinding, AnalysisJob, AnalysisReport
from app.jobs.leases import Lease, finish_attempt
from app.jobs.pipeline import StaticResult, deserialize_result, serialize_result

_SEVERITY_ORDER = {severity: rank for rank, severity in enumerate(Severity)}


def report_fields(result: StaticResult) -> tuple[dict, list[dict]]:
    """Return the stored report columns and ordered finding documents for one result.

    The worker and the versioned contract fixtures both use this, so they cannot drift.
    """
    decision = result.decision
    fields = {
        "max_severity": decision.max_severity, "coverage": decision.coverage.status,
        "coverage_reasons": list(decision.coverage.reasons), "rehearsal": decision.rehearsal,
        "verdict": decision.verdict, "verdict_reasons": list(decision.reasons),
    }
    findings = serialize_result(result)["rules"]["findings"]
    findings.sort(key=lambda item: _SEVERITY_ORDER[item["severity"]], reverse=True)
    return fields, findings


def finalize(db: Session, lease: Lease) -> bool:
    job = db.get(AnalysisJob, lease.job_id)
    if job is None:
        return False
    try:
        result = deserialize_result(job.static_result)
    except (ValidationError, ValueError, TypeError):
        return finish_attempt(db, lease, error_code="invalid_static_result")

    if not finish_attempt(db, lease):
        return False

    fields, findings = report_fields(result)
    report = AnalysisReport(job_id=lease.job_id, **fields)
    db.add(report)
    db.flush()
    db.add_all(
        AnalysisFinding(
            report_id=report.id, position=position, rule_id=finding["rule_id"],
            severity=finding["severity"], details=finding,
        )
        for position, finding in enumerate(findings)
    )
    return True
