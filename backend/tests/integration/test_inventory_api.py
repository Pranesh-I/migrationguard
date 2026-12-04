from datetime import datetime
from uuid import uuid4

import pytest

from tests.integration.browser import browser_headers, use_session
from tests.integration.test_membership import audit_actions, join, register

pytestmark = pytest.mark.integration
API = "/api/v1"
ENVIRONMENT = {"name": "Production", "target_key": "shopsphere-prod", "allowed_schemas": ["public"]}


def mutate(client, method, url, body, status):
    response = client.request(method, url, json=body, headers=browser_headers(client))
    assert response.status_code == status, response.text
    return response.json()


def shop(client, owner):
    url = f"{API}/orgs/{owner['org']}/projects"
    project = mutate(client, "POST", url, {"slug": "shopsphere"}, 201)
    return f"{API}/projects/{project['id']}"


def test_inventory_access_and_pagination(client):
    admin = register(client)
    project = shop(client, admin)
    org_projects = f"{API}/orgs/{admin['org']}/projects"
    assert client.get(org_projects).json()["items"][0]["slug"] == "shopsphere"
    mutate(client, "POST", org_projects, {"slug": "shopsphere"}, 409)
    mutate(client, "PATCH", project, {"slug": "shopsphere-platform"}, 200)
    environments = f"{project}/environments"
    env = mutate(client, "POST", environments, ENVIRONMENT, 201)
    mutate(client, "POST", environments, ENVIRONMENT, 409)
    env_url = f"{environments}/{env['id']}"
    assert mutate(client, "PATCH", env_url, {"allowed_schemas": ["orders"]}, 200)[
        "allowed_schemas"
    ] == ["orders"]
    assert client.get(env_url).json()["target_key"] == ENVIRONMENT["target_key"]

    services = f"{project}/services"
    created = [mutate(client, "POST", services, {"slug": name}, 201)
               for name in ("user", "order", "payment")]
    user_service = f"{services}/{created[0]['id']}"
    assert mutate(client, "PATCH", user_service, {"repository_url": "https://example.test"}, 200)[
        "repository_url"
    ] == "https://example.test"
    assert mutate(client, "PATCH", user_service, {"repository_url": None}, 200)[
        "repository_url"
    ] is None
    mutate(client, "PATCH", user_service, {"slug": "order"}, 409)
    mutate(client, "PATCH", user_service, {"slug": None}, 422)
    mutate(client, "PATCH", user_service, {"repository_url": "a\0b"}, 422)
    mutate(client, "PATCH", user_service, {"project_id": str(uuid4())}, 422)
    assert client.post(services, json={"slug": "notifications"}).status_code == 403

    viewer = join(client, admin, "viewer")
    use_session(client, viewer["token"])
    first = client.get(services, params={"limit": 2}).json()
    second = client.get(services, params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [item["slug"] for item in first["items"] + second["items"]] == [
        "payment", "order", "user",
    ]
    assert second["next_cursor"] is None
    assert client.get(services, params={"cursor": "bad"}).status_code == 422
    assert client.get(services, params={"limit": 101}).status_code == 422
    mutate(client, "POST", services, {"slug": "viewer-write"}, 403)

    developer = join(client, admin, "developer")
    use_session(client, developer["token"])
    assert client.get(environments).json()["items"][0]["id"] == env["id"]
    mutate(client, "PATCH", user_service, {"slug": "developer-write"}, 403)
    mutate(client, "POST", f"{API}/environments/{env['id']}/deployments", {
        "action": "deploy", "service_id": created[0]["id"], "version": "1.0.0",
    }, 403)

    outsider = register(client, "outsider")
    foreign_project = shop(client, outsider)
    assert client.get(org_projects).status_code == 404
    assert client.get(project).status_code == 404
    assert client.get(f"{API}/environments/{env['id']}/deployments").status_code == 404
    assert client.get(f"{foreign_project}/services/{created[0]['id']}").status_code == 404
    mutate(client, "PATCH", user_service, {"slug": "outside-write"}, 404)


def test_deploy_retire_history_and_archive_are_scoped_and_audited(client, engine):
    admin = register(client)
    project = shop(client, admin)
    env = mutate(client, "POST", f"{project}/environments", ENVIRONMENT, 201)
    env_url = f"{project}/environments/{env['id']}"
    staging = mutate(client, "POST", f"{project}/environments", ENVIRONMENT | {
        "name": "Staging",
    }, 201)
    service = mutate(client, "POST", f"{project}/services", {"slug": "payments"}, 201)
    service_url = f"{project}/services/{service['id']}"
    other = mutate(client, "POST", f"{API}/orgs/{admin['org']}/projects", {"slug": "other"}, 201)
    other_service = mutate(client, "POST", f"{API}/projects/{other['id']}/services", {
        "slug": "payments",
    }, 201)
    deployments = f"{API}/environments/{env['id']}/deployments"
    body = {"action": "deploy", "version": "1.0.0", "service_id": service["id"]}
    mutate(client, "POST", deployments, body | {"service_id": other_service["id"]}, 404)
    first = mutate(client, "POST", deployments, body, 201)
    second = mutate(client, "POST", deployments, body | {"version": "1.1.0"}, 201)
    assert first["asserted_by"] == second["asserted_by"] == admin["id"]
    for url in (service_url, env_url, project):
        conflict = mutate(client, "PATCH", url, {"status": "archived"}, 409)
        assert conflict["code"] == "active_deployments"

    retire = {"action": "retire", "deployment_id": first["id"]}
    mutate(client, "POST", f"{API}/environments/{staging['id']}/deployments", retire, 404)
    retired = mutate(client, "POST", deployments, retire, 200)
    assert datetime.fromisoformat(retired["ended_at"]) >= datetime.fromisoformat(
        retired["started_at"]
    )
    assert mutate(client, "POST", deployments, retire, 200) == retired
    active = client.get(deployments, params={"active_only": True}).json()["items"]
    assert [row["id"] for row in active] == [second["id"]]

    mutate(client, "POST", deployments, retire | {"deployment_id": second["id"]}, 200)
    for url in (service_url, env_url, project):
        archived = mutate(client, "PATCH", url, {"status": "archived"}, 200)
        assert archived["archived_at"] and archived["status"] == "archived"
    assert client.get(service_url).json()["status"] == "archived"
    assert client.get(f"{project}/services").json()["items"] == []
    assert client.get(f"{project}/services", params={"include_archived": True}).json()["items"][
        0
    ]["id"] == service["id"]
    mutate(client, "POST", deployments, body, 409)

    newest = client.get(deployments, params={"limit": 1}).json()
    older = client.get(deployments, params={"cursor": newest["next_cursor"]}).json()
    assert [row["id"] for row in newest["items"] + older["items"]] == [second["id"], first["id"]]
    actions = [action for action, _ in audit_actions(engine, admin["org"])]
    assert actions.count("deployments.created") == 2
    assert actions.count("deployments.retired") == 2
    assert actions[-3:] == ["services.archived", "environments.archived", "projects.archived"]
