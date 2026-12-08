from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.db.models import AnalysisJob
from app.db.session import Database
from app.jobs.worker import process_job
from tests.integration.browser import use_session
from tests.integration.test_analysis_submission import _submit
from tests.integration.test_migration_bundles import upload
from tests.integration.test_snapshots import manifest, post, scope

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(("change", "verdict", "needs_rehearsal"), [
    ("DROP COLUMN email", "BLOCK", False),
    ("ADD COLUMN note text", "REVIEW", True),
])
def test_manual_upload_preserves_static_results_from_pinned_inputs(
    client, tenants, platform_database, engine, change, verdict, needs_rehearsal,
):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    environment = scope(owner)
    base = post(client, environment + "/snapshots", manifest(columns=[{
        "name": "email", "position": 1, "type": "text", "nullable": True,
        "default": None, "identity": None, "generated": None,
    }]), 201).json()
    post(client, environment + "/baseline", {"snapshot_id": base["id"]}, 200)
    post(client, environment + "/declared-dependencies", {
        "service_id": owner.inventory.service_id, "version": "1.0.0",
        "schema": "public", "table": "users", "column": "email",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "provenance": "pinned declaration",
    }, 201)

    migration = upload(client, owner, [
        {"path": "change.sql", "sql": f"ALTER TABLE public.users {change};"},
    ])
    accepted = _submit(client, migration)
    assert accepted.status_code == 202, accepted.text
    job_id = UUID(accepted.json()["job_id"])

    new_baseline = post(client, environment + "/snapshots", manifest(), 201).json()
    post(client, environment + "/baseline", {"snapshot_id": new_baseline["id"]}, 200)
    database = Database(platform_database.runtime)
    try:
        assert process_job(database, job_id)
        assert not process_job(database, job_id)
    finally:
        database.close()

    with Session(engine) as db:
        job = db.get(AnalysisJob, job_id)
        assert (job.state, job.phase, job.attempt, job.lease_expires_at) == (
            "COMPLETED", "report_ready", 1, None,
        )
        result = job.static_result
        assert result["projection_complete"] and result["baseline_matches"]
        assert result["decision"]["verdict"] == verdict
        assert result["rehearsal_required"] is needs_rehearsal
        assert result["decision"]["rehearsal"] == "SKIPPED"
        finding, = result["rules"]["findings"]
        assert finding["source"]["path"] == "change.sql"
        if verdict == "BLOCK":
            affected, = finding["affected_versions"]
            assert affected["service_id"] == owner.inventory.service_id
            assert affected["dependencies"][0]["provenance"] == "pinned declaration"
