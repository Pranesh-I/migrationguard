import json
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.analysis.report_contract import shareable_excerpt
from app.db.models import AnalysisFinding, AnalysisJob, AnalysisReport, AuditEvent, OutboxEvent
from app.db.session import Database
from app.jobs import report
from app.jobs.reconciler import reconcile_once
from app.jobs.worker import process_job
from tests.contract.reports.openapi_check import load_openapi, response_schema, schema_errors
from tests.contract.reports.scenarios import FIXTURES
from tests.integration.browser import browser_headers, use_session
from tests.integration.test_analysis_submission import _baseline, _submit
from tests.integration.test_migration_bundles import upload
from tests.integration.test_snapshots import scope

pytestmark = pytest.mark.integration


def _structure(value):
    """Key structure of a JSON document, ignoring values and list lengths."""
    if isinstance(value, dict):
        return {key: _structure(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_structure(value[0])] if value else []
    return None


def _assert_matches_frozen_contract(report, job):
    spec = load_openapi()
    report_schema = response_schema(spec, "/api/v1/reports/{report_id}")
    assert schema_errors(report, report_schema, spec) == []
    assert schema_errors(job, response_schema(spec, "/api/v1/jobs/{job_id}"), spec) == []
    frozen = json.loads((FIXTURES / "01_destructive.json").read_text(encoding="utf-8"))
    real_finding, frozen_finding = report["findings"][0], frozen["report"]["findings"][0]
    assert report.keys() == frozen["report"].keys() and job.keys() == frozen["job"].keys()
    assert _structure(real_finding).keys() == _structure(frozen_finding).keys()
    assert _structure(real_finding["source"]) == _structure(frozen_finding["source"])
    assert shareable_excerpt(report).keys() == frozen["excerpt"].keys()


def _upload_job(client, owner):
    use_session(client, owner.developer["token"])
    migration = upload(client, owner, [{
        "path": "changes.sql",
        "sql": (
            "ALTER TABLE public.users ADD COLUMN note text;"
            "ALTER TABLE public.users RENAME COLUMN note TO memo;"
        ),
    }])
    response = _submit(client, migration)
    assert response.status_code == 202, response.text
    return response.json()


def test_report_status_history_provenance_and_reruns(client, tenants, engine, platform_database):
    owner, foreign = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    submitted = _upload_job(client, owner)
    use_session(client, owner.admin["token"])
    job_url = submitted["status_url"]
    job_id = UUID(submitted["job_id"])
    rerun_url = job_url + "/rerun"
    pending_response = client.get(job_url)
    pending = pending_response.json()
    assert (pending["state"], pending["phase"], pending["report_id"]) == ("QUEUED", None, None)
    assert pending_response.headers["X-Can-Rerun"] == "false"
    assert client.post(rerun_url, headers=browser_headers(client)).status_code == 409

    database = Database(platform_database.runtime)
    try:
        assert process_job(database, job_id)
        assert not process_job(database, job_id)
    finally:
        database.close()

    admin_response = client.get(job_url)
    status = admin_response.json()
    assert status["state"] == "COMPLETED" and status["finished_at"]
    assert admin_response.headers["X-Can-Rerun"] == "true"
    report_id = status["report_id"]
    report_url = f"/api/v1/reports/{report_id}"
    use_session(client, owner.viewer["token"])
    result = client.get(report_url)
    assert result.status_code == 200, result.text
    output = result.json()
    assert output["job_id"] == str(job_id) and output["verdict"] == "BLOCK"
    viewer_response = client.get(job_url)
    assert viewer_response.headers["X-Can-Rerun"] == "false"
    _assert_matches_frozen_contract(output, viewer_response.json())
    assert [f["severity"] for f in output["findings"]] == ["HIGH", "LOW"]
    assert [f["source"]["statement_index"] for f in output["findings"]] == [2, 1]
    assert {f["source"]["path"] for f in output["findings"]} == {"changes.sql"}
    assert client.post(rerun_url, headers=browser_headers(client)).status_code == 403
    for url in (scope(owner) + "/jobs", scope(owner) + "/reports"):
        assert len(client.get(url).json()["items"]) == 1
    use_session(client, foreign.admin["token"])
    for url in (job_url, report_url, scope(owner) + "/jobs", scope(owner) + "/reports"):
        assert client.get(url).status_code == 404
    assert client.post(rerun_url, headers=browser_headers(client)).status_code == 404

    use_session(client, owner.developer["token"])
    assert client.get(job_url).headers["X-Can-Rerun"] == "true"
    reruns = [client.post(rerun_url, headers=browser_headers(client)) for _ in range(2)]
    assert all(r.status_code == 202 for r in reruns)
    ids = [UUID(r.json()["job_id"]) for r in reruns]
    page = client.get(scope(owner) + "/jobs", params={"limit": 1}).json()
    followup = client.get(scope(owner) + "/jobs", params={"cursor": page["next_cursor"]}).json()
    assert [r["job_id"] for r in page["items"] + followup["items"]] == [
        str(ids[1]), str(ids[0]), str(job_id),
    ]
    with Session(engine) as db:
        original = db.get(AnalysisJob, job_id)
        for generation, identifier in enumerate(ids, 1):
            new = db.get(AnalysisJob, identifier)
            assert new.evidence_snapshot_id == original.evidence_snapshot_id
            assert new.rerun_generation == generation and new.state == "QUEUED"
            event = db.scalar(select(OutboxEvent).where(OutboxEvent.job_id == identifier))
            assert event.kind == "ANALYSIS_QUEUED"
            audit = db.scalar(select(AuditEvent).where(
                AuditEvent.target_id == str(identifier), AuditEvent.action == "analysis.rerun",
            ))
            assert audit.details["previous_job_id"] == str(job_id)


def test_report_and_terminal_state_roll_back_together(
    client, tenants, platform_database, monkeypatch,
):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    job_id = UUID(_upload_job(client, owner)["job_id"])
    database = Database(platform_database.runtime)
    finalize = report.finalize

    def fail_after_writes(db, lease):
        assert finalize(db, lease)
        db.flush()
        raise RuntimeError("simulated interruption after writes")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(report, "finalize", fail_after_writes)
            with pytest.raises(RuntimeError, match="simulated interruption"):
                process_job(database, job_id)
        with database.session() as db:
            job = db.get(AnalysisJob, job_id)
            assert job.state == "RUNNING" and job.phase == "report_ready"
            assert db.scalar(select(AnalysisReport).where(AnalysisReport.job_id == job_id)) is None
            db.execute(update(AnalysisJob).where(AnalysisJob.id == job_id).values(
                lease_expires_at=func.clock_timestamp() - timedelta(seconds=1),
            ))
        assert reconcile_once(database).requeued >= 1
        assert process_job(database, job_id)
        with database.session() as db:
            job = db.get(AnalysisJob, job_id)
            final = db.scalars(select(AnalysisReport).where(AnalysisReport.job_id == job_id)).one()
            assert (job.state, job.attempt) == ("COMPLETED", 2)
            assert db.scalar(select(func.count()).select_from(AnalysisFinding).where(
                AnalysisFinding.report_id == final.id,
            )) == 2
    finally:
        database.close()
