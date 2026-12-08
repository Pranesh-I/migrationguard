"""Frozen v1 report contract shared by the API, the dashboard and the GitHub check.

Adding a value to an enumeration below is a compatible change. Renaming or removing
one, or changing a field's meaning, requires a new REPORT_FORMAT and new fixtures in
backend/tests/contract/reports/. See docs/report-contract.md.
"""

import re
from typing import Any, Final

REPORT_FORMAT: Final = "report-v1"
# The rule catalog these IDs were frozen against. A test keeps it equal to the analyzer's.
FROZEN_RULE_CATALOG: Final = "postgresql-v1"

RULE_IDS: Final = frozenset({
    # Destructive: always HIGH, CRITICAL across several configured critical objects.
    "schema.drop_table", "schema.drop_column", "schema.rename_table", "schema.rename_column",
    # Require review, or HIGH when rehearsal or evidence proves incompatibility.
    "schema.alter_column_type", "schema.set_not_null", "schema.drop_not_null",
    "schema.create_index", "schema.drop_index", "schema.add_constraint",
    "schema.drop_constraint", "schema.custom_expression", "schema.add_not_null_column",
    "schema.add_column_default", "schema.add_column_shape_dependency",
    # Low risk when supported and covered.
    "schema.add_nullable_column", "schema.create_table",
    # Anything the analyzer cannot model.
    "schema.unsupported_operation",
})
SEVERITIES: Final = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
VERDICTS: Final = ("PASS", "REVIEW", "BLOCK")
REHEARSAL_STATES: Final = ("PASSED", "FAILED", "SKIPPED", "ERROR")
COVERAGE_STATES: Final = ("OBSERVED", "UNKNOWN")
VERDICT_REASONS: Final = frozenset({
    "high_or_critical_severity", "rehearsal_failed",  # BLOCK
    "medium_severity", "rehearsal_error", "rehearsal_skipped", "unknown_coverage",
    "baseline_mismatch", "unsupported_change",  # REVIEW
})
REPORT_COVERAGE_REASONS: Final = frozenset({
    "missing_inventory", "missing_baseline", "missing_heartbeat", "stale_heartbeat",
    "snapshot_mismatch", "unresolved_queries", "dropped_queries", "cutoff_overlap",
})
JOB_STATES: Final = ("QUEUED", "RUNNING", "COMPLETED", "FAILED")
# error_code on a QUEUED job explains the pending retry; on a FAILED job it is terminal.
RETRYABLE_JOB_ERRORS: Final = frozenset({
    "temporary_worker_failure", "lease_expired", "attempts_exhausted",
})
PERMANENT_JOB_ERRORS: Final = frozenset({"invalid_frozen_input", "invalid_static_result"})
# Finding reasons and evidence reasons are open sets of machine codes in this shape.
# They never carry SQL text, literals or user-written notes.
REASON_CODE: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")
EXCERPT_FINDING_LIMIT: Final = 20


def _object_label(key: dict[str, Any] | None) -> str | None:
    if key is None:
        return None
    parts = (key["schema"], key["table"], key["name"])
    if key["kind"] == "table":
        parts = (key["schema"], key["name"])
    return ".".join(part for part in parts if part is not None)


def _codes(values: list[str]) -> list[str]:
    # Defense in depth: drop anything that is not a plain code rather than risk echoing text.
    return [value for value in values if REASON_CODE.fullmatch(value)]


def shareable_excerpt(report: dict[str, Any]) -> dict[str, Any]:
    """Reduce a ReportDetail JSON document to what may leave the platform.

    The excerpt names schema objects, statement positions, affected service versions,
    rule IDs, reason codes and remediation. It omits evidence provenance, declaring users,
    snapshot digests and byte offsets, and the report never holds SQL text.
    """
    findings = report["findings"]
    return {
        "report_format": REPORT_FORMAT,
        "report_id": report["report_id"],
        "verdict": report["verdict"],
        "max_severity": report["max_severity"],
        "coverage": report["coverage"],
        "coverage_reasons": _codes(report["coverage_reasons"]),
        "rehearsal": report["rehearsal"],
        "verdict_reasons": _codes(report["verdict_reasons"]),
        "findings_total": len(findings),
        "findings": [
            {
                "rule_id": finding["rule_id"],
                "severity": finding["severity"],
                "object": _object_label(finding["object_key"]),
                "file": finding["source"]["path"],
                "statement_index": finding["source"]["statement_index"],
                "reasons": _codes(finding["reasons"]),
                "coverage": finding["coverage"]["status"],
                "affected_versions": [
                    {"service_id": group["service_id"], "version": group["version"]}
                    for group in finding["affected_versions"]
                ],
                "uncertain_versions": [
                    {"service_id": group["service_id"], "version": group["version"]}
                    for group in finding["uncertain_evidence"]
                ],
                "remediation": finding["remediation"],
            }
            for finding in findings[:EXCERPT_FINDING_LIMIT]
        ],
    }


def failure_excerpt(job: dict[str, Any]) -> dict[str, Any]:
    """Describe a FAILED job that produced no report, for a failing check with a retry hint."""
    if job["state"] != "FAILED" or job["report_id"] is not None:
        raise ValueError("Only a failed job without a report has a failure excerpt")
    retryable = job["error_code"] in RETRYABLE_JOB_ERRORS
    return {
        "report_format": REPORT_FORMAT,
        "job_id": job["job_id"],
        "state": "FAILED",
        "error_code": job["error_code"],
        "retryable": retryable,
        "message": (
            "MigrationGuard could not finish this analysis. Request a new check to retry."
            if retryable else
            "MigrationGuard could not analyze these inputs. Ask an organization admin to "
            "review the job before retrying."
        ),
    }
