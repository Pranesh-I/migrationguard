from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import AuditEvent, Environment, GitHubBinding
from app.integrations.github.client import GitHubClient
from tests.integration.browser import browser_headers, use_session
from tests.integration.test_snapshots import manifest, post, scope

pytestmark = pytest.mark.integration


def test_github_binding_requires_admin_approved_installation_and_baseline(
    client, tenants, engine, tmp_path, monkeypatch,
):
    home, foreign = tenants
    installation, repository = 61, 62
    url = scope(home) + "/github-binding"
    use_session(client, home.admin["token"])
    baseline = post(client, scope(home) + "/snapshots", manifest(), 201).json()["id"]
    post(client, scope(home) + "/baseline", {"snapshot_id": baseline}, 200)
    payload = {
        "installation_id": installation, "repository_id": repository, "base_branch": "main",
        "sql_directory": "db/migrations", "baseline_snapshot_id": baseline,
    }
    with Session(engine) as db:
        org_id = db.get(Environment, UUID(home.inventory.environment_id)).org_id
    settings = client.app.state.settings
    settings.github_app_id = 123
    settings.github_private_key_file = tmp_path / "unused.pem"
    settings.github_installation_organizations = {installation: org_id}
    calls = []

    def verify(self, installation_id, repository_id, base_branch):
        calls.append((installation_id, repository_id, base_branch))
        if repository_id != repository:
            raise ApiError(404, "github_repository_unavailable", "GitHub repository unavailable")

    monkeypatch.setattr(GitHubClient, "verify_repository", verify)

    def put(path, changes=None):
        return client.put(path, json=payload | (changes or {}), headers=browser_headers(client))

    for member, status in (
        (home.developer, 403), (home.viewer, 403), (foreign.admin, 404),
    ):
        use_session(client, member["token"])
        assert put(url).status_code == status
        assert client.get(url).status_code == status

    foreign_baseline = post(client, scope(foreign) + "/snapshots", manifest(), 201).json()["id"]
    post(client, scope(foreign) + "/baseline", {"snapshot_id": foreign_baseline}, 200)
    assert put(
        scope(foreign) + "/github-binding", {"baseline_snapshot_id": foreign_baseline},
    ).status_code == 404
    use_session(client, home.admin["token"])
    assert client.put(url, json=payload).status_code == 403
    assert put(url, {"installation_id": 63}).status_code == 404
    assert put(url, {"baseline_snapshot_id": str(uuid4())}).status_code == 404
    assert put(url, {"sql_directory": "db/../migrations"}).status_code == 422
    assert not calls

    assert put(url, {"repository_id": 63}).status_code == 404
    assert client.get(url).status_code == 404
    for _ in range(2):
        result = put(url)
        assert result.status_code == 200, result.text
        assert result.json() == payload | {"environment_id": home.inventory.environment_id}
    assert client.get(url).json() == result.json()

    assert put(url, {"repository_id": 63}).status_code == 404
    assert client.get(url).json() == result.json()
    with Session(engine) as db:
        row = db.get(GitHubBinding, UUID(home.inventory.environment_id))
        assert row.org_id == org_id and str(row.baseline_snapshot_id) == baseline
        events = db.scalars(select(AuditEvent).where(
            AuditEvent.action == "github_binding.saved",
            AuditEvent.target_id == home.inventory.environment_id,
        )).all()
        assert len(events) == 1 and events[0].details == {"snapshot_id": baseline}
