"""Serve the compiled dashboard and real API with disposable browser-test data."""

import os
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from app.analysis.verdict import RehearsalStatus
from app.core.settings import Settings
from app.db.models import ApprovedFixtureRecipe
from app.db.session import Database
from app.jobs.leases import Phase, claim_job, finish_attempt
from app.jobs.pipeline import FrozenInputs
from app.jobs.worker import process_job
from app.main import create_app
from tests.conftest import disposable_platform_database
from tests.integration import browser
from tests.integration.tenants import API, ENVIRONMENT
from tests.integration.test_snapshots import manifest

PORT = int(os.environ.get("BROWSER_TEST_PORT", "18074"))
ORIGIN = f"http://127.0.0.1:{PORT}"
DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class PassingRehearsal:
    def rehearse(self, inputs: FrozenInputs) -> RehearsalStatus:
        return RehearsalStatus.PASSED


def post(client, path, data, expected=201):
    response = client.post(f"{API}{path}", json=data, headers=browser.browser_headers(client))
    if response.status_code != expected:
        raise RuntimeError(f"Fixture request {path} returned HTTP {response.status_code}")
    return response.json()


def seed(client, database, fixture_owner):
    admin = browser.register(client, "browser-admin")
    viewer = browser.join(client, admin, "viewer", label="browser-viewer")
    browser.use_session(client, admin["token"])
    project = post(client, f"/orgs/{admin['org']}/projects", {"slug": "shopsphere"})["id"]
    environment = post(client, f"/projects/{project}/environments", ENVIRONMENT)["id"]
    scope = f"/environments/{environment}"
    columns = [
        {"name": name, "position": position, "type": data_type, "nullable": False,
         "default": None, "identity": None, "generated": None}
        for position, (name, data_type) in enumerate((("id", "bigint"), ("email", "text")), 1)
    ]
    snapshot = post(client, f"{scope}/snapshots", manifest(columns=columns))
    post(client, f"{scope}/baseline", {"snapshot_id": snapshot["id"]}, 200)
    recipe_id = uuid4()
    with fixture_owner.session() as db:
        db.add(ApprovedFixtureRecipe(
            id=recipe_id, recipe_key="browser-fixture", org_id=UUID(snapshot["org_id"]),
            project_id=UUID(project), environment_id=UUID(environment),
        ))

    for service, column in (("user", "email"), ("order", "email"), ("payment", "id")):
        service_path = f"/projects/{project}/services"
        service_id = post(client, service_path, {"slug": service})["id"]
        version = f"{service}-v1"
        deployment = post(client, f"{scope}/deployments", {
            "action": "deploy", "service_id": service_id, "version": version,
        })
        credential = post(client, f"/services/{service_id}/telemetry-tokens", {
            "environment_id": environment,
        })
        timestamp = deployment["started_at"]
        response = client.post(f"{API}/telemetry/query-batches", json={
            "batch_id": str(uuid4()), "sent_at": timestamp, "version": version,
            "snapshot_sha256": snapshot["sha256"],
            "coverage": {"seen": 1, "unresolved": 0, "dropped": 0},
            "observations": [{
                "schema": "public", "table": "users", "column": column,
                "kind": "column", "operation": "SELECT", "observed_at": timestamp, "count": 1,
            }],
        }, headers={"Authorization": f"Bearer {credential['token']}"})
        if response.status_code != 200:
            raise RuntimeError(f"Fixture telemetry returned HTTP {response.status_code}")

    def submit(path, sql):
        migration = post(client, f"{scope}/migrations", {
            "recipe_id": str(recipe_id), "files": [{"path": path, "sql": sql}],
        })
        accepted = post(client, f"/migrations/{migration['id']}/analyses", {}, 202)
        return UUID(accepted["job_id"])

    def completed(path, sql, verdict):
        job = submit(path, sql)
        assert process_job(database, job, runner=PassingRehearsal())
        status = client.get(f"{API}/jobs/{job}").json()
        report = status["report_id"]
        result = client.get(f"{API}/reports/{report}").json()
        assert result["verdict"] == verdict, result["verdict_reasons"]
        return report

    golden = completed("drop_email.sql", "ALTER TABLE public.users DROP COLUMN email;", "BLOCK")
    additive = completed("add_note.sql", "ALTER TABLE public.users ADD COLUMN note text;", "PASS")
    failed = submit("failed.sql", "SELECT 1;")
    with database.session() as db:
        lease = claim_job(db, failed, (Phase.PREPARE,))
        assert lease is not None and finish_attempt(db, lease, error_code="attempts_exhausted")
    return {
        "admin": admin["email"], "viewer": viewer["email"],
        "golden": golden, "additive": additive, "failed": str(failed),
    }


def serve():
    if not (DIST / "index.html").is_file():
        raise RuntimeError("Build the frontend before running browser tests")
    browser.ORIGIN = ORIGIN
    with disposable_platform_database() as platform:
        settings = Settings(
            database_url=platform.runtime.render_as_string(hide_password=False),
            celery_broker_url=os.environ["TEST_REDIS_URL"], app_origin=ORIGIN,
            auth_rate_limit=200, dependency_timeout_seconds=10,
        )
        app = create_app(settings)
        with (
            TestClient(app, base_url=ORIGIN) as client,
            closing(Database(platform.runtime)) as database,
            closing(Database(platform.migration)) as fixture_owner,
        ):
            fixtures = seed(client, database, fixture_owner)

        app.mount("/assets", StaticFiles(directory=DIST / "assets"))

        @app.get("/_browser-test/fixtures", include_in_schema=False)
        def test_fixtures():
            return fixtures

        for path in ("/", "/login", "/projects", "/dependencies", "/migrations",
                     "/jobs/{identifier}", "/reports/{identifier}"):
            app.add_api_route(path, dashboard, include_in_schema=False)

        uvicorn.run(app, host="127.0.0.1", port=PORT, access_log=False)


def dashboard():
    return FileResponse(DIST / "index.html")


if __name__ == "__main__":
    serve()
