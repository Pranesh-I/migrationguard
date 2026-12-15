from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import (
    AuditEvent,
    CoverageBucket,
    DeclaredDependency,
    Environment,
    ObservationBucket,
    TelemetryBatch,
)
from app.telemetry import tokens
from tests.integration.browser import browser_headers, use_session
from tests.integration.tenants import API, ENVIRONMENT

pytestmark = pytest.mark.integration


def issue(client, inventory, *, service_id=None):
    return client.post(
        f"{API}/services/{service_id or inventory.service_id}/telemetry-tokens",
        json={"environment_id": inventory.environment_id}, headers=browser_headers(client),
    )


def assert_invalid(engine, secret):
    with Session(engine) as db, pytest.raises(ApiError) as error:
        tokens.authenticate(db, secret)
    assert (error.value.status_code, error.value.code) == (401, "invalid_telemetry_token")


def test_admin_issues_rotates_and_revokes_a_scoped_hash(client, tenants, engine):
    tenant, _ = tenants
    use_session(client, tenant.admin["token"])
    response = issue(client, tenant.inventory)
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    issued = response.json()
    assert set(issued) == {"id", "token", "service_id", "environment_id", "target_key"}
    assert issued["target_key"] == ENVIRONMENT["target_key"]
    assert issued["service_id"] == tenant.inventory.service_id
    assert issued["environment_id"] == tenant.inventory.environment_id
    secret = issued["token"]
    path = f"{API}/telemetry-tokens/{issued['id']}"
    batch_id = uuid4()

    with Session(engine) as db, db.begin():
        row = tokens.authenticate(db, secret)
        assert row.project_id == UUID(tenant.inventory.project_id)
        assert row.environment_id == UUID(tenant.inventory.environment_id)
        assert row.service_id == UUID(tenant.inventory.service_id)
        assert row.token_hash == sha256(secret.encode("ascii")).hexdigest()
        db.add(TelemetryBatch(org_id=row.org_id, token_id=row.id, batch_id=batch_id))
    assert client.get(path).status_code == 405

    response = client.post(f"{path}/rotate", headers=browser_headers(client))
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    replacement = response.json()
    rotated = replacement["token"]
    assert rotated != secret
    assert replacement == issued | {"token": rotated}
    assert_invalid(engine, secret)
    assert_invalid(engine, tenant.admin["token"])
    with Session(engine) as db:
        row = tokens.authenticate(db, rotated)
        assert db.get(TelemetryBatch, (row.org_id, row.id, batch_id)) is not None

    for _ in range(2):
        response = client.delete(path, headers=browser_headers(client))
        assert response.status_code == 204 and not response.content
    assert_invalid(engine, rotated)
    assert client.post(f"{path}/rotate", headers=browser_headers(client)).status_code == 409
    with Session(engine) as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.target_id == issued["id"])).all()
        assert sorted(row.action for row in events) == [
            "service_token.issued", "service_token.revoked", "service_token.rotated",
        ]
        assert all(row.details == {} for row in events)


def test_token_management_cannot_cross_scope_and_retargeting_invalidates_token(
    client, tenants, seed_inventory, engine, database_state,
):
    tenant, foreign = tenants
    other_project = seed_inventory(tenant.admin, slug="other-project")
    use_session(client, tenant.admin["token"])
    issued = issue(client, tenant.inventory).json()
    path = f"{API}/telemetry-tokens/{issued['id']}"
    before = database_state()

    for invalid_service in (foreign.inventory.service_id, other_project.service_id):
        assert issue(client, tenant.inventory, service_id=invalid_service).status_code == 404
    assert issue(client, foreign.inventory).status_code == 404
    assert client.delete(path).status_code == 403
    for actor, status in ((tenant.viewer, 403), (tenant.developer, 403), (foreign.admin, 404)):
        use_session(client, actor["token"])
        assert issue(client, tenant.inventory).status_code == status
        assert client.post(f"{path}/rotate", headers=browser_headers(client)).status_code == status
        assert client.delete(path, headers=browser_headers(client)).status_code == status
    assert database_state() == before

    with Session(engine) as db, db.begin():
        db.get(Environment, UUID(tenant.inventory.environment_id)).target_key = "different-target"
    assert_invalid(engine, issued["token"])
    use_session(client, tenant.admin["token"])
    assert client.post(f"{path}/rotate", headers=browser_headers(client)).status_code == 409
    assert client.delete(path, headers=browser_headers(client)).status_code == 204


def test_admin_lists_only_scoped_token_metadata_without_credentials(client, tenants):
    home, foreign = tenants
    use_session(client, foreign.admin["token"])
    foreign_token = issue(client, foreign.inventory).json()
    use_session(client, home.admin["token"])
    first = issue(client, home.inventory).json()
    second = issue(client, home.inventory).json()
    assert client.delete(
        f"{API}/telemetry-tokens/{first['id']}", headers=browser_headers(client),
    ).status_code == 204

    path = f"{API}/environments/{home.inventory.environment_id}/telemetry-tokens"
    response = client.get(path, params={"limit": 1})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    page = response.json()
    assert page["next_cursor"]
    next_page = client.get(path, params={"limit": 1, "cursor": page["next_cursor"]})
    assert next_page.status_code == 200
    assert next_page.json()["next_cursor"] is None
    by_id = {item["id"]: item for item in page["items"] + next_page.json()["items"]}
    assert set(by_id) == {first["id"], second["id"]}
    assert by_id[first["id"]]["revoked_at"] is not None
    assert by_id[second["id"]]["revoked_at"] is None
    for item in by_id.values():
        assert set(item) == {
            "id", "environment_id", "service_id", "target_key", "created_at", "revoked_at",
        }
        assert item["environment_id"] == home.inventory.environment_id
    assert all(token["token"] not in response.text + next_page.text
               for token in (first, second, foreign_token))

    for actor, status in ((home.viewer, 403), (home.developer, 403), (foreign.admin, 404)):
        use_session(client, actor["token"])
        assert client.get(path).status_code == status
    use_session(client, None)
    assert client.get(path).status_code == 401


def test_daily_storage_enforces_scope_replay_and_utc_day(client, tenants, engine):
    tenant, foreign = tenants
    use_session(client, tenant.admin["token"])
    secret = issue(client, tenant.inventory).json()["token"]
    at = datetime(2026, 12, 7, 23, 59, tzinfo=UTC)
    with Session(engine) as db, db.begin():
        token = tokens.authenticate(db, secret)
        scope = {
            "org_id": token.org_id, "project_id": token.project_id,
            "environment_id": token.environment_id, "service_id": token.service_id,
            "version": "1.0.0",
        }
        bucket = scope | {"day": at.date(), "snapshot_sha256": "a" * 64}
        observation = bucket | {
            "schema_name": "public", "table_name": "users", "column_name": "email",
            "kind": "column", "operation": "SELECT", "count": 1,
            "first_observed_at": at, "last_observed_at": at,
        }
        receipt = {"org_id": token.org_id, "token_id": token.id, "batch_id": uuid4()}
        db.add_all([
            ObservationBucket(**observation),
            CoverageBucket(**bucket, last_heartbeat_at=at, seen=1),
            TelemetryBatch(**receipt),
            DeclaredDependency(
                **scope, schema_name="public", table_name="users", column_name="email",
                provenance="Reviewed service inventory", declared_by=UUID(tenant.admin["id"]),
                expires_at=datetime.now(UTC) + timedelta(days=7),
            ),
        ])
        db.flush()
        wrong_day = observation | {"day": (at + timedelta(days=1)).date()}
        wrong_service = bucket | {"service_id": UUID(foreign.inventory.service_id)}
        for invalid, sqlstate in (
            (TelemetryBatch(**receipt), "23505"),
            (ObservationBucket(**wrong_day), "23514"),
            (CoverageBucket(**wrong_service), "23503"),
        ):
            with pytest.raises(IntegrityError) as error, db.begin_nested():
                db.add(invalid)
                db.flush()
            assert error.value.orig.sqlstate == sqlstate
    for table, column in (
        (TelemetryBatch, "created_at"), (ObservationBucket, "day"),
        (CoverageBucket, "day"), (DeclaredDependency, "expires_at"),
    ):
        indexes = inspect(engine).get_indexes(table.__tablename__)
        assert [column] in [index["column_names"] for index in indexes]
