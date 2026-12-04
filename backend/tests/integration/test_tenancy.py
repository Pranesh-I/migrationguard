"""Exercise tenant boundaries using real signed-in accounts and persisted data."""

from dataclasses import dataclass
from uuid import uuid4

import pytest

from tests.integration.browser import AUTH, accept, browser_headers, invite, use_session
from tests.integration.tenants import API, ENVIRONMENT, Tenant

pytestmark = pytest.mark.integration

ORG = f"{API}/orgs/{{org}}"
PROJECT = f"{API}/projects/{{project_id}}"
ENVIRONMENTS = f"{PROJECT}/environments"
SERVICES = f"{PROJECT}/services"
DEPLOYMENTS = f"{API}/environments/{{environment_id}}/deployments"


@dataclass(frozen=True)
class Probe:
    method: str
    route: str
    allowed_status: int = 200
    body: dict | None = None

    def send(self, client, scope, headers):
        return client.request(
            self.method, self.route.format(**scope), json=self.body, headers=headers,
        )


def route_scope(tenant: Tenant) -> dict[str, str]:
    return {"org": tenant.org, "user_id": tenant.viewer["id"], **vars(tenant.inventory)}


def scoped_probes(target: Tenant) -> tuple[Probe, ...]:
    return (
        Probe("GET", f"{ORG}/members"),
        Probe("POST", f"{ORG}/invitations", 201, {
            "email": f"invited-{uuid4().hex}@example.test", "role": "viewer",
        }),
        Probe("PATCH", f"{ORG}/members/{{user_id}}", body={"role": "developer"}),
        Probe("GET", f"{ORG}/projects"),
        Probe("POST", f"{ORG}/projects", 201, {"slug": "second-project"}),
        Probe("GET", PROJECT),
        Probe("PATCH", PROJECT, body={"slug": "updated-project"}),
        Probe("GET", ENVIRONMENTS),
        Probe("POST", ENVIRONMENTS, 201, {**ENVIRONMENT, "name": "Staging"}),
        Probe("GET", f"{ENVIRONMENTS}/{{environment_id}}"),
        Probe("PATCH", f"{ENVIRONMENTS}/{{environment_id}}", body={"name": "Production updated"}),
        Probe("GET", SERVICES),
        Probe("POST", SERVICES, 201, {"slug": "orders"}),
        Probe("GET", f"{SERVICES}/{{service_id}}"),
        Probe("PATCH", f"{SERVICES}/{{service_id}}", body={"slug": "payments-updated"}),
        Probe("GET", DEPLOYMENTS),
        Probe("POST", DEPLOYMENTS, 201, {
            "action": "deploy", "service_id": target.inventory.service_id, "version": "2.0.0",
        }),
        Probe("POST", DEPLOYMENTS, body={
            "action": "retire", "deployment_id": target.inventory.deployment_id,
        }),
    )


def assert_denied(response, status, code):
    assert response.status_code == status, (
        response.request.method, response.request.url.path, response.text,
    )
    error = response.json()
    assert error["code"] == code
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_every_scoped_route_hides_foreign_resources_and_changes_nothing(
    client, tenants, database_state,
):
    org_a, org_b = tenants
    openapi = client.get(f"{API}/openapi.json").json()
    scoped_operations = {
        (method.upper(), path)
        for path, methods in openapi["paths"].items()
        for method, operation in methods.items()
        if set(operation.get("tags", [])) & {"organizations", "inventory"}
    }
    assert {(probe.method, probe.route) for probe in scoped_probes(org_b)} == scoped_operations
    before = database_state()
    for caller, foreign in ((org_a, org_b), (org_b, org_a)):
        for actor in (caller.admin, caller.developer, caller.viewer):
            use_session(client, actor["token"])
            headers = browser_headers(client)
            who = client.get(f"{AUTH}/me").json()
            assert who["id"] == actor["id"]
            assert [membership["org_slug"] for membership in who["memberships"]] == [caller.org]
            for probe in scoped_probes(foreign):
                assert_denied(probe.send(client, route_scope(foreign), headers), 404, "not_found")
    assert database_state() == before


def test_forged_children_and_deployment_actions_do_not_cross_scopes(
    client, tenants, seed_inventory, database_state,
):
    org_a, org_b = tenants
    second_project = seed_inventory(org_a.admin, slug="secondary")
    scope = route_scope(org_a)
    use_session(client, org_a.admin["token"])
    headers = browser_headers(client)
    before = database_state()

    assert_denied(Probe("PATCH", f"{ORG}/members/{{user_id}}", body={"role": "admin"}).send(
        client, scope | {"user_id": org_b.viewer["id"]}, headers,
    ), 404, "not_found")

    for wrong_parent in (org_b.inventory, second_project):
        forged = scope | {
            "environment_id": wrong_parent.environment_id, "service_id": wrong_parent.service_id,
        }
        for probe in (
            Probe("GET", f"{ENVIRONMENTS}/{{environment_id}}"),
            Probe("PATCH", f"{ENVIRONMENTS}/{{environment_id}}", body={"name": "Forged edit"}),
            Probe("GET", f"{SERVICES}/{{service_id}}"),
            Probe("PATCH", f"{SERVICES}/{{service_id}}", body={"slug": "forged-edit"}),
        ):
            assert_denied(probe.send(client, forged, headers), 404, "not_found")

        for body in (
            {"action": "deploy", "service_id": wrong_parent.service_id, "version": "9.9.9"},
            {"action": "retire", "deployment_id": wrong_parent.deployment_id},
        ):
            probe = Probe("POST", DEPLOYMENTS, body=body)
            assert_denied(probe.send(client, scope, headers), 404, "not_found")
    assert database_state() == before


def test_role_matrix_and_list_results_stay_inside_the_organization(client, tenants, database_state):
    org_a, _ = tenants
    scope = route_scope(org_a)
    probes = scoped_probes(org_a)
    before = database_state()
    for actor in (org_a.viewer, org_a.developer, org_a.admin):
        use_session(client, actor["token"])
        headers = browser_headers(client)
        for route, ids in (
            (f"{ORG}/projects", {org_a.inventory.project_id}),
            (ENVIRONMENTS, {org_a.inventory.environment_id}),
            (SERVICES, {org_a.inventory.service_id}),
            (DEPLOYMENTS, {org_a.inventory.deployment_id}),
        ):
            response = Probe("GET", route).send(client, scope, headers)
            assert response.status_code == 200
            assert {row["id"] for row in response.json()["items"]} == ids
        members = Probe("GET", f"{ORG}/members").send(client, scope, headers)
        assert members.status_code == 200
        assert {row["user_id"] for row in members.json()} == {
            org_a.admin["id"], org_a.developer["id"], org_a.viewer["id"],
        }

        for probe in probes:
            response = probe.send(client, scope, headers)
            if probe.method == "GET" or actor == org_a.admin:
                assert response.status_code == probe.allowed_status, response.text
            else:
                assert_denied(response, 403, "forbidden")
        if actor != org_a.admin:
            assert database_state() == before


def test_foreign_account_cannot_consume_an_invitation(client, tenants, database_state):
    org_a, org_b = tenants
    issued = invite(client, org_b.admin, f"pending-{uuid4().hex}@example.test", "viewer")
    assert issued.status_code == 201
    before = database_state()
    response = accept(client, issued.json()["token"], session=org_a.admin["token"])
    assert_denied(response, 403, "invitation_mismatch")
    assert database_state() == before
