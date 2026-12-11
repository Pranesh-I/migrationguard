"""Rehearsal verdict and eligibility checks through the broker and public report API."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.executable import PROFILE
from app.db.models import SandboxRun
from tests.integration.tenants import API
from tests.integration.test_runner_broker import (
    BASE,
    bearer,
    issue,
    submit_pinned_fixture,
    submit_with_fixture,
)
from tests.integration.test_sandbox_continuation import (
    _claim,
    _submit_result,
    _success,
    _work,
)
from tests.integration.test_sandbox_continuation import (
    database as database,
)
from tests.integration.test_sandbox_continuation import (
    platform_database as platform_database,
)
from tests.integration.test_snapshots import manifest
from tests.integration.test_telemetry_ingest import _batch, _issue, _snapshot, _submit

pytestmark = pytest.mark.integration


def _report(client, job_id):
    response = client.get(f"{API}/jobs/{job_id}")
    assert response.status_code == 200, response.text
    job = response.json()
    assert job["state"] == "COMPLETED" and job["report_id"] is not None
    response = client.get(f"{API}/reports/{job['report_id']}")
    assert response.status_code == 200, response.text
    return response.json()


def _outcome(case, lease):
    if case == "sql_error":
        return _success(
            lease, status="FAILED", error_code="sql_error", sqlstate="2BP01",
            file_sequence=1, statement_index=1,
            final_schema_sha256=lease["baseline_sha256"], invariants={},
        )
    if case == "invariant_failed":
        return _success(lease, status="FAILED", error_code="invariant_failed", invariants={
            "schema_matches": True, "fixture_integrity": True, "row_count_preserved": False,
        })
    if case == "baseline_mismatch":
        return {
            "status": "ERROR", "duration_ms": 10, "error_code": "baseline_mismatch",
            "baseline_schema_sha256": "0" * 64,
        }
    return _success(lease)


@pytest.mark.parametrize(
    ("case", "coverage", "rehearsal", "verdict", "reasons"), [
        ("low_risk", "OBSERVED", "PASSED", "PASS", []),
        ("low_risk", "UNKNOWN", "PASSED", "REVIEW", ["unknown_coverage"]),
        ("sql_error", "OBSERVED", "FAILED", "BLOCK", ["rehearsal_failed"]),
        ("invariant_failed", "OBSERVED", "FAILED", "BLOCK", ["rehearsal_failed"]),
        ("baseline_mismatch", "OBSERVED", "ERROR", "REVIEW", ["rehearsal_error"]),
    ],
)
def test_public_report_rehearsal_branch_matrix(
    client, tenants, platform_database, database, case, coverage, rehearsal, verdict, reasons,
):
    owner, _ = tenants
    snapshot = _snapshot(client, owner, "email")
    if coverage == "OBSERVED":
        adapter = _issue(client, owner)
        batch = _batch(snapshot) | {"version": "1.0.0"}
        assert _submit(client, adapter, batch).json()["snapshot_matches_baseline"]
    token = issue(client, owner)
    job_id = submit_pinned_fixture(client, owner, platform_database, snapshot)
    assert _work(database, job_id)
    lease = _claim(client, token)
    outcome = _outcome(case, lease)
    response = _submit_result(client, token, lease, outcome)
    assert response.status_code == 200, response.text
    assert _work(database, job_id)

    report = _report(client, job_id)
    assert (report["coverage"], report["rehearsal"], report["verdict"]) == (
        coverage, rehearsal, verdict,
    )
    assert report["max_severity"] == "LOW"
    assert report["verdict_reasons"] == reasons


@pytest.mark.parametrize(
    "case", ["unsupported_baseline", "unregistered_fixture", "statement_limit"],
)
def test_rejected_rehearsals_complete_static_review_without_allocating_guest(
    client, tenants, engine, platform_database, database, case,
):
    owner, _ = tenants
    token = issue(client, owner)
    options = {}
    if case == "unsupported_baseline":
        baseline = manifest()
        baseline["schemas"][0]["tables"] = []
        baseline["unsupported_features"] = [{
            "schema": "public", "relation": "users", "name": "users", "kind": "partitioned_table",
        }]
        options["baseline_document"] = baseline
    elif case == "unregistered_fixture":
        options["fixture"] = "unreviewed-v1"
    else:
        options["sql"] = "\n".join(
            f"ALTER TABLE public.users ADD COLUMN col{index} integer;"
            for index in range(PROFILE.max_statements + 1)
        )

    job_id, _ = submit_with_fixture(client, owner, platform_database, **options)
    assert _work(database, job_id)
    assert client.post(f"{BASE}/leases", headers=bearer(token)).status_code == 204
    with Session(engine) as db:
        assert db.scalar(select(SandboxRun.id).where(SandboxRun.job_id == job_id)) is None
    report = _report(client, job_id)
    assert (report["rehearsal"], report["verdict"]) == ("SKIPPED", "REVIEW")
    assert "rehearsal_skipped" in report["verdict_reasons"]
    if case == "unsupported_baseline":
        assert "unsupported_change" in report["verdict_reasons"]
