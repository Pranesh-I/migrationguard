"""Keep dashboard resource authorization and browser mutation guards explicit."""

from contextlib import closing
from uuid import UUID

import pytest

from app.db.session import Database
from app.jobs.worker import process_job
from tests.integration.browser import browser_headers, use_session
from tests.integration.test_analysis_submission import _baseline
from tests.integration.test_job_reports import _upload_job
from tests.integration.test_migration_bundles import FILES
from tests.integration.test_snapshots import scope

pytestmark = pytest.mark.integration


@pytest.fixture
def resources(client, tenants, platform_database):
    home, foreign = tenants
    use_session(client, home.admin["token"])
    _baseline(client, home)
    submitted = _upload_job(client, home)
    job = submitted["job_id"]
    with closing(Database(platform_database.runtime)) as database:
        assert process_job(database, UUID(job))
    result = client.get(submitted["status_url"]).json()
    migration = client.get(scope(home) + "/migrations").json()["items"][0]["id"]
    return home, foreign, job, migration, result["report_id"]


def test_dashboard_read_matrix_hides_foreign_resources(client, resources, database_state):
    home, foreign, job, migration, report = resources
    reads = [
        scope(home) + suffix for suffix in ("/dependencies", "/migrations", "/jobs", "/reports")
    ] + [f"/api/v1/jobs/{job}", f"/api/v1/reports/{report}"]
    privileged = [
        (f"/api/v1/migrations/{migration}", 403),
        (scope(home) + "/telemetry-tokens", 403),
    ]
    before = database_state()
    for actor in (None, foreign.admin, foreign.developer, foreign.viewer,
                  home.viewer, home.developer, home.admin):
        use_session(client, actor["token"] if actor else None)
        base = 401 if actor is None else (404 if actor in (
            foreign.admin, foreign.developer, foreign.viewer,
        ) else 200)
        for path in reads:
            response = client.get(path)
            assert response.status_code == base, (path, response.text)
            if base != 200:
                assert "X-Can-Rerun" not in response.headers
                assert response.json()["request_id"] == response.headers["X-Request-ID"]
        for path, viewer_status in privileged:
            expected = base
            if base == 200 and (actor == home.viewer or (
                path.endswith("telemetry-tokens") and actor == home.developer
            )):
                expected = viewer_status
            assert client.get(path).status_code == expected
    assert database_state() == before


def test_dashboard_denied_writes_and_csrf_change_nothing(client, resources, database_state):
    home, foreign, job, migration, _ = resources
    mutations = [
        (scope(home) + "/migrations", {"files": FILES}),
        (f"/api/v1/migrations/{migration}/analyses", {}),
        (f"/api/v1/jobs/{job}/rerun", None),
        (f"/api/v1/services/{home.inventory.service_id}/telemetry-tokens",
         {"environment_id": home.inventory.environment_id}),
    ]
    before = database_state()
    for actor, status in ((None, 401), (home.viewer, 403),
                          (foreign.admin, 404), (foreign.developer, 404), (foreign.viewer, 404)):
        use_session(client, actor["token"] if actor else None)
        headers = browser_headers(client)
        for path, body in mutations:
            response = client.post(path, json=body, headers=headers)
            assert response.status_code == status, (path, response.text)
    use_session(client, home.admin["token"])
    for path, body in mutations:
        assert client.post(path, json=body).status_code == 403
        headers = browser_headers(client) | {"Origin": "https://foreign.example.test"}
        assert client.post(path, json=body, headers=headers).status_code == 403
    assert database_state() == before
