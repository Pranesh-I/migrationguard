import json
from uuid import UUID

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.analysis.schema import MAX_MANIFEST_BYTES, canonicalize_manifest
from app.db.models import AuditEvent, Environment, SchemaSnapshot
from tests.integration.browser import browser_headers, use_session
from tests.integration.tenants import API

pytestmark = pytest.mark.integration


def manifest(schema="public", columns=None):
    return {
        "manifest_version": 1, "postgres_major": 16, "unsupported_features": [],
        "schemas": [{"name": schema, "tables": [{
            "name": "users", "columns": columns or [], "constraints": [], "indexes": [],
        }]}],
    }


def scope(tenant):
    return f"{API}/environments/{tenant.inventory.environment_id}"


def post(client, path, payload, status, *, headers=None):
    response = client.post(path, json=payload, headers=headers or browser_headers(client))
    assert response.status_code == status, response.text
    return response


def test_import_select_and_read_immutable_snapshot_history(client, tenants, engine):
    org, _ = tenants
    use_session(client, org.admin["token"])
    headers = browser_headers(client)
    environment = scope(org)
    original = manifest()
    first = post(client, environment + "/snapshots", original, 201, headers=headers).json()
    assert first["imported_by"] == org.admin["id"]
    assert first["source"] == "collector"
    assert first["target_key"] == "shopsphere-prod"
    assert first["sha256"] == canonicalize_manifest(json.dumps(original).encode()).sha256
    assert "manifest" not in first
    chosen = post(client, environment + "/baseline", {"snapshot_id": first["id"]}, 200,
                  headers=headers)
    assert chosen.json()["baseline_snapshot_id"] == first["id"]

    newer = manifest(columns=[{
        "name": "email", "position": 1, "type": "text", "nullable": True,
        "default": None, "identity": None, "generated": None,
    }])
    second = post(client, environment + "/snapshots", newer, 201, headers=headers).json()
    assert second["id"] != first["id"] and second["sha256"] != first["sha256"]
    env_url = (f"{API}/projects/{org.inventory.project_id}/environments/"
               f"{org.inventory.environment_id}")
    assert client.get(env_url).json()["baseline_snapshot_id"] == first["id"]

    listing = client.get(environment + "/snapshots", params={"limit": 1}).json()
    assert listing["items"] == [second]
    older = client.get(environment + "/snapshots", params={"cursor": listing["next_cursor"]})
    assert older.json() == {"items": [first], "next_cursor": None}
    detail = client.get(f"{API}/snapshots/{first['id']}")
    assert detail.json() == {**first, "manifest": original}
    diff = client.get(f"{API}/snapshots/{first['id']}/diff", params={"to": second["id"]})
    assert diff.status_code == 200
    assert diff.json()["changes"][0]["name"] == "email"
    assert diff.json()["changes"][0]["operation"] == "added"

    switched = post(client, environment + "/baseline", {"snapshot_id": second["id"]}, 200)
    post(client, environment + "/baseline", {"snapshot_id": second["id"]}, 200)
    assert client.get(env_url).json()["baseline_snapshot_id"] == second["id"]
    with Session(engine) as db:
        events = list(db.scalars(select(AuditEvent).where(
            AuditEvent.target_id == org.inventory.environment_id,
            AuditEvent.action == "baseline.selected",
        ).order_by(AuditEvent.created_at)))
        assert [event.details for event in events] == [
            {"snapshot_id": first["id"]},
            {"snapshot_id": second["id"], "previous_snapshot_id": first["id"]},
        ]
        assert events[-1].request_id == UUID(switched.headers["X-Request-ID"])
        assert events[-1].actor_user_id == UUID(org.admin["id"])
        assert db.get(SchemaSnapshot, UUID(first["id"])).manifest == original


def test_snapshot_permissions_and_cross_environment_selection(client, tenants, engine):
    first, second = tenants
    use_session(client, first.admin["token"])
    headers = browser_headers(client)
    home = scope(first)
    snapshot = post(client, home + "/snapshots", manifest(), 201, headers=headers).json()
    choice = {"snapshot_id": snapshot["id"]}
    other_environment = post(client, f"{API}/projects/{first.inventory.project_id}/environments", {
        "name": "Testing", "target_key": "testing", "allowed_schemas": ["public"],
    }, 201, headers=headers).json()
    same_org = f"{API}/environments/{other_environment['id']}/baseline"
    assert post(client, same_org, choice, 404, headers=headers).json()["code"] == "not_found"
    other = post(client, f"{API}/environments/{other_environment['id']}/snapshots",
                 manifest(), 201, headers=headers).json()
    diff_url = f"{API}/snapshots/{snapshot['id']}/diff"
    assert client.get(diff_url, params={"to": other["id"]}).status_code == 404
    post(client, scope(second) + "/baseline", choice, 404, headers=headers)

    for member in (first.viewer, first.developer):
        use_session(client, member["token"])
        headers = browser_headers(client)
        assert client.get(home + "/snapshots").status_code == 200
        assert client.get(f"{API}/snapshots/{snapshot['id']}").status_code == 200
        post(client, home + "/baseline", choice, 403, headers=headers)
        post(client, home + "/snapshots", manifest(), 403, headers=headers)
    use_session(client, second.admin["token"])
    headers = browser_headers(client)
    assert client.get(f"{API}/snapshots/{snapshot['id']}").status_code == 404
    assert client.get(diff_url, params={"to": snapshot["id"]}).status_code == 404
    assert client.get(home + "/snapshots").status_code == 404
    post(client, home + "/snapshots", manifest(), 404, headers=headers)
    post(client, scope(second) + "/baseline", choice, 404, headers=headers)

    for statement in (
        update(SchemaSnapshot).where(SchemaSnapshot.id == UUID(snapshot["id"])).values(manifest={}),
        delete(SchemaSnapshot).where(SchemaSnapshot.id == UUID(snapshot["id"])),
    ):
        with Session(engine) as db, pytest.raises(DBAPIError, match="immutable"):
            db.execute(statement)
    with Session(engine) as db, pytest.raises(DBAPIError, match="baseline_snapshot_scope"):
        db.execute(
            update(Environment).where(Environment.id == UUID(other_environment["id"]))
            .values(baseline_snapshot_id=UUID(snapshot["id"])),
        )


def test_import_rejects_invalid_schema_media_and_size(client, tenants):
    org, _ = tenants
    use_session(client, org.admin["token"])
    headers = browser_headers(client)
    url = scope(org) + "/snapshots"
    assert client.post(url, json=manifest()).status_code == 403
    rejected = post(client, url, manifest("separate"), 422, headers=headers)
    assert rejected.json()["code"] == "schema_not_allowed"
    invalid = post(client, url, manifest() | {"postgres_major": 17}, 422, headers=headers)
    assert invalid.json()["code"] == "invalid_manifest"
    unsupported = client.post(url, content=b"{}", headers=headers)
    assert unsupported.status_code == 415
    oversized = client.post(url, content=b" " * (MAX_MANIFEST_BYTES + 1),
                            headers=headers | {"Content-Type": "application/json"})
    assert oversized.status_code == 413
    assert oversized.json()["code"] == "manifest_too_large"
    assert client.get(url).json()["items"] == []
