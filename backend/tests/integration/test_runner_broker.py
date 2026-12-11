from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.analysis.executable import PROFILE, RECIPES
from app.db.models import AnalysisJob, ApprovedFixtureRecipe, RunnerCredential, SandboxRun
from app.jobs.leases import Phase, claim_job
from tests.integration.browser import browser_headers, use_session
from tests.integration.tenants import ENVIRONMENT
from tests.integration.test_analysis_submission import _baseline, _submit
from tests.integration.test_migration_bundles import upload
from tests.integration.test_snapshots import post, scope

pytestmark = pytest.mark.integration

BASE = "/api/v1/internal/runner"
IMAGE = "sha256:" + "a" * 64
SQL = "ALTER TABLE public.users ADD COLUMN nickname text;"


@pytest.fixture(autouse=True)
def approved_image(auth_settings):
    auth_settings.runner_image_digest = IMAGE


def credential_url(tenant):
    return f"{BASE}/environments/{tenant.inventory.environment_id}/credentials"


def issue(client, tenant):
    use_session(client, tenant.admin["token"])
    response = client.post(credential_url(tenant), headers=browser_headers(client))
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def bearer(credential):
    return {"Authorization": f"Bearer {credential['token']}"}


def submit_with_fixture(
    client, tenant, platform_database, *, sql=SQL, fixture="shopsphere-v1", baseline_document=None,
):
    use_session(client, tenant.admin["token"])
    if baseline_document is None:
        baseline = _baseline(client, tenant)
    else:
        baseline = post(client, scope(tenant) + "/snapshots", baseline_document, 201).json()
        post(client, scope(tenant) + "/baseline", {"snapshot_id": baseline["id"]}, 200)
    job_id = submit_pinned_fixture(
        client, tenant, platform_database, baseline, sql=sql, fixture=fixture,
    )
    return job_id, baseline


def submit_pinned_fixture(
    client, tenant, platform_database, baseline, *, sql=SQL, fixture="shopsphere-v1",
):
    use_session(client, tenant.admin["token"])
    recipe_id = uuid4()
    owner_engine = create_engine(platform_database.migration, hide_parameters=True)
    try:
        with Session(owner_engine) as db, db.begin():
            db.add(ApprovedFixtureRecipe(
                id=recipe_id, recipe_key=fixture, org_id=UUID(baseline["org_id"]),
                project_id=UUID(baseline["project_id"]),
                environment_id=UUID(baseline["environment_id"]),
            ))
    finally:
        owner_engine.dispose()
    migration = upload(client, tenant, [{"path": "01-change.sql", "sql": sql}],
                       recipe_id=str(recipe_id))
    submitted = _submit(client, migration)
    assert submitted.status_code == 202, submitted.text
    return UUID(submitted.json()["job_id"])


def queue(client, tenant, engine, platform_database, *, sql=SQL, fixture="shopsphere-v1"):
    job_id, baseline = submit_with_fixture(
        client, tenant, platform_database, sql=sql, fixture=fixture,
    )
    with Session(engine) as db, db.begin():
        attempt = claim_job(db, job_id, (Phase.PREPARE,)).attempt
        run = SandboxRun(id=uuid4(), job_id=job_id, attempt=attempt)
        db.add(run)
        run_id = run.id
    return run_id, baseline


def result_url(run_id):
    return f"{BASE}/leases/{run_id}/result"


def result_body(lease, **overrides):
    return {
        "job_id": lease["job_id"], "attempt": lease["attempt"], "lease_id": lease["lease_id"],
        "result": {"status": "PASSED", "duration_ms": 20, "final_schema_sha256": "a" * 64},
    } | overrides


def test_admin_issues_and_revokes_scope_limited_secret(client, tenants, engine, database_state):
    owner, other = tenants
    for actor, tenant, status in (
        (owner.viewer, owner, 403), (owner.developer, owner, 403), (other.admin, owner, 404),
    ):
        use_session(client, actor["token"])
        before = database_state()
        response = client.post(credential_url(tenant), headers=browser_headers(client))
        assert response.status_code == status, response.text
        assert database_state() == before
    use_session(client, owner.admin["token"])
    assert client.post(credential_url(owner)).status_code == 403
    assert client.post(f"{BASE}/leases").status_code == 401

    token = issue(client, owner)
    with Session(engine) as db:
        row = db.get(RunnerCredential, UUID(token["id"]))
        assert row.token_hash == sha256(token["token"].encode()).hexdigest()
        assert str(row.environment_id) == token["environment_id"]
    url = f"{credential_url(owner)}/{token['id']}"
    use_session(client, other.admin["token"])
    assert client.delete(url, headers=browser_headers(client)).status_code == 404
    use_session(client, owner.admin["token"])
    for _ in range(2):
        assert client.delete(url, headers=browser_headers(client)).status_code == 204
    assert client.post(f"{BASE}/leases", headers=bearer(token)).status_code == 401


def test_cross_environment_claims_and_result_receipt_are_fenced(
    client, tenants, engine, platform_database, database_state,
):
    owner, other = tenants
    # Include another environment in the same project as well as a different tenant.
    use_session(client, owner.admin["token"])
    created = client.post(
        f"/api/v1/projects/{owner.inventory.project_id}/environments",
        json=ENVIRONMENT | {"name": "Staging"}, headers=browser_headers(client),
    )
    assert created.status_code == 201, created.text
    staging_inventory = replace(owner.inventory, environment_id=created.json()["id"])
    staging = replace(owner, inventory=staging_inventory)
    foreign = (issue(client, staging), issue(client, other))
    owner_token = issue(client, owner)
    another_runner = issue(client, owner)
    run_id, baseline = queue(client, owner, engine, platform_database)
    before = database_state()
    for token in foreign:
        assert client.post(f"{BASE}/leases", headers=bearer(token)).status_code == 204
    assert database_state() == before

    def claim(_):
        return client.post(f"{BASE}/leases", headers=bearer(owner_token))

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = sorted(workers.map(claim, range(2)), key=lambda response: response.status_code)
    issued, empty = responses
    assert (issued.status_code, empty.status_code) == (200, 204), issued.text
    assert issued.headers["Cache-Control"] == "no-store"
    lease = issued.json()
    assert lease["sandbox_run_id"] == str(run_id)
    assert lease["profile"] == PROFILE.name and lease["image_digest"] == IMAGE
    assert lease["bootstrap_sha256"] == RECIPES["shopsphere-v1"].bootstrap_sha256
    assert lease["baseline_sha256"] == baseline["sha256"]
    assert lease["files"] == [{
        "sequence": 1, "path": "01-change.sql", "sql_text": SQL,
        "sha256": sha256(SQL.encode()).hexdigest(),
    }]
    url = result_url(run_id)
    body = result_body(lease)
    body["result"].update({
        "baseline_schema_sha256": lease["baseline_sha256"],
        "invariants": {"schema_matches": True, "row_count_preserved": True},
        "schema_diff": {"total_changes": 1, "changes": [{
            "schema_name": "public", "table": "users", "name": "nickname",
            "object_type": "column", "operation": "added",
        }]},
    })
    before = database_state()
    for token in (*foreign, another_runner):
        assert client.post(url, json=body, headers=bearer(token)).status_code == 404
    for forged in ({"job_id": str(uuid4())}, {"attempt": 2}, {"lease_id": str(uuid4())}):
        response = client.post(url, json=body | forged, headers=bearer(owner_token))
        assert response.status_code == 409 and response.json()["code"] == "stale_runner_lease"
    assert database_state() == before

    def settle(_):
        return client.post(url, json=body, headers=bearer(owner_token))

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(settle, range(2))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    with Session(engine) as db:
        row = db.get(SandboxRun, run_id)
        job = db.get(AnalysisJob, row.job_id)
        assert row.status == "PASSED" and row.result_sha256 == first.json()["result_sha256"]
        assert row.result == body["result"]
        assert datetime.fromisoformat(lease["expires_at"]) <= job.lease_expires_at
    after = database_state()
    assert {name for name in after if after[name] != before[name]} == {"sandbox_runs"}
    conflicting = body | {"result": body["result"] | {"duration_ms": 21}}
    response = client.post(url, json=conflicting, headers=bearer(owner_token))
    assert response.status_code == 409 and response.json()["code"] == "runner_result_conflict"
    assert settle(0).json() == first.json()
    assert database_state() == after


def test_expired_attempt_and_result_bounds(client, tenants, engine, platform_database):
    owner, _ = tenants
    token = issue(client, owner)
    run_id, _ = queue(client, owner, engine, platform_database)
    headers = bearer(token)
    response = client.post(f"{BASE}/leases", headers=headers)
    assert response.status_code == 200, response.text
    lease = response.json()
    url, body = result_url(run_id), result_body(lease)
    for values, status in (({"duration_ms": 60001}, 422), ({"raw_sql": SQL}, 422)):
        invalid = body | {"result": body["result"] | values}
        assert client.post(url, json=invalid, headers=headers).status_code == status
    oversized = client.post(url, content=b" " * 4097,
                            headers=headers | {"Content-Type": "application/json"})
    assert oversized.status_code == 413
    with Session(engine) as db, db.begin():
        run = db.get(SandboxRun, run_id)
        now = db.scalar(select(func.clock_timestamp()))
        run.started_at = now - timedelta(seconds=2)
        run.lease_expires_at = now - timedelta(seconds=1)
    stale = client.post(url, json=body, headers=headers)
    assert stale.status_code == 409 and stale.json()["code"] == "stale_runner_lease"
    assert client.post(f"{BASE}/leases", headers=headers).status_code == 204
    with Session(engine) as db, db.begin():
        run = db.get(SandboxRun, run_id)
        assert run.result is None and run.result_sha256 is None
        run.lease_expires_at = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=30)
        db.get(AnalysisJob, run.job_id).attempt += 1
    assert client.post(url, json=body, headers=headers).status_code == 409


def test_unreviewed_inputs_are_not_sent_to_a_runner(client, tenants, engine, platform_database):
    owner, _ = tenants
    token = issue(client, owner)
    run_id, _ = queue(client, owner, engine, platform_database, sql="SELECT 1;")
    response = client.post(f"{BASE}/leases", headers=bearer(token))
    assert response.status_code == 204 and response.content == b""
    with Session(engine) as db:
        row = db.get(SandboxRun, run_id)
        assert row.status == "ERROR" and row.lease_id is None
        assert row.result == {"decision": "REVIEW", "reason": "unsupported_execution_grammar"}
