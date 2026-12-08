"""Freeze report-v1: fixtures, OpenAPI shape, rule IDs, codes and excerpt privacy."""

import json
import re
from pathlib import Path
from typing import get_args

import pytest

import app.analysis.rules as rules_module
import app.analysis.verdict as verdict_module
from app.analysis import report_contract as contract
from app.analysis.rules import _DESTRUCTIVE, RULE_CATALOG_VERSION, Severity
from app.analysis.verdict import RehearsalStatus, Verdict
from app.api.schemas.dependencies import CoverageReason, CoverageStatus
from app.api.schemas.jobs import JobStatus
from tests.contract.reports.openapi_check import load_openapi, response_schema, schema_errors
from tests.contract.reports.scenarios import FIXTURES, PRIVATE_MARKERS, SCENARIOS, build, render

pytestmark = pytest.mark.unit
APP = Path(rules_module.__file__).parents[1]
SCENARIO_KEYS = {"destructive", "additive", "uncertainty", "unsupported", "platform_failure"}


def _fixture(key: str) -> dict:
    path, = FIXTURES.glob(f"*_{key}.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _literals(module, pattern: str) -> set[str]:
    return set(re.findall(pattern, Path(module.__file__).read_text(encoding="utf-8")))


def test_fixture_set_covers_every_required_scenario():
    assert {scenario.key for scenario in SCENARIOS} == SCENARIO_KEYS
    assert sorted(path.name for path in FIXTURES.glob("*.json")) == sorted(
        f"{scenario.number:02d}_{scenario.key}.json" for scenario in SCENARIOS
    )


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda item: item.key)
def test_fixtures_equal_current_analyzer_output(scenario):
    # A diff here means report output changed. Version the contract or fix the regression;
    # regenerate only for compatible changes (see scenarios.py).
    path = FIXTURES / f"{scenario.number:02d}_{scenario.key}.json"
    assert path.read_text(encoding="utf-8") == render(build(scenario))


@pytest.mark.parametrize("key", sorted(SCENARIO_KEYS))
def test_fixtures_match_the_published_openapi_contract(key):
    spec = load_openapi()
    document = _fixture(key)
    job_schema = response_schema(spec, "/api/v1/jobs/{job_id}")
    assert schema_errors(document["job"], job_schema, spec) == []
    if document["report"] is not None:
        report_schema = response_schema(spec, "/api/v1/reports/{report_id}")
        assert schema_errors(document["report"], report_schema, spec) == []
        assert document["job"]["report_id"] == document["report"]["report_id"]
        assert document["report"]["report_format"] == contract.REPORT_FORMAT


def test_golden_outcomes_are_frozen():
    outcome = {
        key: (
            report["verdict"], report["max_severity"], report["coverage"], report["rehearsal"],
            [(f["rule_id"], f["severity"]) for f in report["findings"]],
        )
        for key in SCENARIO_KEYS - {"platform_failure"}
        for report in [_fixture(key)["report"]]
    }
    assert outcome == {
        "destructive": ("BLOCK", "HIGH", "OBSERVED", "SKIPPED", [("schema.drop_column", "HIGH")]),
        "additive": ("PASS", "LOW", "OBSERVED", "PASSED", [("schema.add_nullable_column", "LOW")]),
        "uncertainty": (
            "REVIEW", "LOW", "UNKNOWN", "PASSED", [("schema.add_nullable_column", "LOW")],
        ),
        "unsupported": ("REVIEW", "MEDIUM", "UNKNOWN", "SKIPPED", [
            ("schema.add_column_default", "MEDIUM"),
            ("schema.unsupported_operation", "MEDIUM"),
            ("schema.unsupported_operation", "MEDIUM"),
        ]),
    }
    finding, = _fixture("destructive")["report"]["findings"]
    assert [group["version"] for group in finding["affected_versions"]] == ["user-v1", "order-v1"]
    assert "unsupported_change" in _fixture("unsupported")["report"]["verdict_reasons"]
    assert _fixture("uncertainty")["report"]["verdict_reasons"] == ["unknown_coverage"]
    failure = _fixture("platform_failure")
    assert failure["report"] is None and failure["job"]["state"] == "FAILED"
    assert failure["excerpt"]["retryable"] is True
    assert "retry" in failure["excerpt"]["message"]


def test_frozen_enumerations_match_the_engine():
    assert RULE_CATALOG_VERSION == contract.FROZEN_RULE_CATALOG
    emitted = _literals(rules_module, r'"(schema\.[a-z_]+)"') | {
        f"schema.{kind.value}" for kind in _DESTRUCTIVE
    }
    assert emitted == contract.RULE_IDS
    assert tuple(Severity) == contract.SEVERITIES
    assert tuple(Verdict) == contract.VERDICTS
    assert tuple(RehearsalStatus) == contract.REHEARSAL_STATES
    assert get_args(CoverageStatus) == contract.COVERAGE_STATES
    assert set(get_args(CoverageReason)) == contract.REPORT_COVERAGE_REASONS
    assert _literals(verdict_module, r'(?:block|review)\.append\("([a-z_]+)"\)') == (
        contract.VERDICT_REASONS
    )
    assert get_args(JobStatus.model_fields["state"].annotation) == contract.JOB_STATES
    job_errors = set()
    for source in (APP / "jobs").glob("*.py"):
        job_errors |= set(re.findall(
            r'error_code\s*=\s*"([a-z_]+)"', source.read_text(encoding="utf-8"),
        ))
    assert job_errors == contract.RETRYABLE_JOB_ERRORS | contract.PERMANENT_JOB_ERRORS


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda item: item.key)
def test_private_sql_values_never_reach_reports_or_excerpts(scenario):
    # Check the saved fixture and fresh analyzer output, so regenerating cannot hide a leak.
    for document in (_fixture(scenario.key), build(scenario)):
        sql = "".join(item["sql"] for item in document["migration_files"])
        assert any(marker in sql for marker in PRIVATE_MARKERS), "fixture lacks private markers"
        shared = json.dumps({"report": document["report"], "excerpt": document["excerpt"]})
        for marker in PRIVATE_MARKERS:
            assert marker not in shared
        report = document["report"] or {
            "findings": [], "coverage_reasons": [], "verdict_reasons": [],
        }
        codes = report["coverage_reasons"] + report["verdict_reasons"] + [
            code for finding in report["findings"]
            for code in finding["reasons"] + finding["coverage"]["reasons"]
        ]
        assert all(contract.REASON_CODE.fullmatch(code) for code in codes)


def test_excerpt_omits_provenance_and_free_text():
    report = _fixture("destructive")["report"]
    finding = report["findings"][0]
    declared = {
        "source": "declared", "id": "6f1c2a10-0000-4000-8000-0000000000d1",
        "service_id": finding["affected_versions"][0]["service_id"], "version": "user-v1",
        "schema_name": "public", "table_name": "users", "column_name": "email",
        "declared_by": "6f1c2a10-0000-4000-8000-0000000000d2",
        "created_at": "2026-12-07T11:00:00Z", "expires_at": "2026-12-08T11:00:00Z",
        "provenance": "PRIVATE note from the on-call engineer", "status": "current",
        "reason": None,
    }
    finding["affected_versions"][0]["dependencies"].append(declared)
    finding["reasons"].append("Free text: PRIVATE value")
    report["verdict_reasons"].append("DROP COLUMN email PRIVATE")

    excerpt = contract.shareable_excerpt(report)
    text = json.dumps(excerpt)
    for leaked in ("PRIVATE", "declared_by", "provenance", "snapshot_sha256", "start_offset"):
        assert leaked not in text
    shared, = excerpt["findings"]
    assert shared["object"] == "public.users.email"
    assert shared["file"] == "0001_drop_email.sql" and shared["statement_index"] == 1
    assert shared["reasons"] == ["destructive_change"]
    assert [v["version"] for v in shared["affected_versions"]] == ["user-v1", "order-v1"]


def test_excerpt_caps_findings_and_reports_the_total():
    report = _fixture("unsupported")["report"]
    report["findings"] = report["findings"] * 10
    excerpt = contract.shareable_excerpt(report)
    assert excerpt["findings_total"] == 30
    assert len(excerpt["findings"]) == contract.EXCERPT_FINDING_LIMIT


def test_failure_excerpt_only_describes_failed_jobs_without_reports():
    completed = _fixture("additive")["job"]
    with pytest.raises(ValueError):
        contract.failure_excerpt(completed)
    permanent = _fixture("platform_failure")["job"] | {"error_code": "invalid_frozen_input"}
    excerpt = contract.failure_excerpt(permanent)
    assert excerpt["retryable"] is False and "admin" in excerpt["message"]
