from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import telemetry
from app.api.schemas.telemetry import MAX_BATCH_BYTES
from app.core.errors import ApiError
from app.db.models import CoverageBucket, ObservationBucket, TelemetryBatch
from tests.integration.browser import browser_headers, use_session
from tests.integration.tenants import API
from tests.integration.test_snapshots import manifest

pytestmark = pytest.mark.integration
ROUTE = f"{API}/telemetry/query-batches"


def _snapshot(client, tenant, column, *, select_baseline=True):
    columns = [{
        "name": column, "position": 1, "type": "text", "nullable": True,
        "default": None, "identity": None, "generated": None,
    }]
    use_session(client, tenant.admin["token"])
    path = f"{API}/environments/{tenant.inventory.environment_id}"
    response = client.post(f"{path}/snapshots", json=manifest(columns=columns),
                           headers=browser_headers(client))
    assert response.status_code == 201, response.text
    snapshot = response.json()
    if select_baseline:
        response = client.post(f"{path}/baseline", json={"snapshot_id": snapshot["id"]},
                               headers=browser_headers(client))
        assert response.status_code == 200, response.text
    return snapshot


def _issue(client, tenant):
    use_session(client, tenant.admin["token"])
    response = client.post(
        f"{API}/services/{tenant.inventory.service_id}/telemetry-tokens",
        json={"environment_id": tenant.inventory.environment_id}, headers=browser_headers(client),
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def target(client, tenants):
    tenant, _ = tenants
    snapshot = _snapshot(client, tenant, "email")
    return tenant, snapshot, _issue(client, tenant)


def _batch(snapshot, *, at=None, heartbeat=False):
    at = (at or datetime.now(UTC)).isoformat()
    return {
        "batch_id": str(uuid4()), "sent_at": at, "version": "order-v1",
        "snapshot_sha256": snapshot["sha256"],
        "observations": [] if heartbeat else [{
            "schema": "public", "table": "users", "column": "email", "kind": "column",
            "operation": "SELECT", "observed_at": at, "count": 1,
        }],
        "coverage": {"seen": int(not heartbeat), "unresolved": 0, "dropped": 0, "gaps": {}},
    }


def _submit(client, credential, batch, status=200):
    response = client.post(ROUTE, json=batch,
                           headers={"Authorization": f"Bearer {credential['token']}"})
    assert response.status_code == status, response.text
    return response


def _rows(db, model, snapshot):
    return list(db.scalars(select(model).where(model.org_id == UUID(snapshot["org_id"]))))


def _set_ingest_clock(monkeypatch, now):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(telemetry, "datetime", FixedClock)


def test_concurrent_retries_and_rotation_count_one_batch(client, target, engine, monkeypatch):
    _, snapshot, credential = target
    batch = _batch(snapshot)
    barrier = Barrier(2)
    store = telemetry.ingest.ingest

    def synchronized_store(*args):
        barrier.wait(timeout=5)
        return store(*args)

    with monkeypatch.context() as patches:
        patches.setattr(telemetry.ingest, "ingest", synchronized_store)
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: _submit(client, credential, batch), range(2)))

    assert {response.json()["duplicate"] for response in responses} == {True, False}
    assert all(response.json()["snapshot_matches_baseline"] for response in responses)
    rotated = client.post(f"{API}/telemetry-tokens/{credential['id']}/rotate",
                          headers=browser_headers(client))
    assert rotated.status_code == 200
    _submit(client, credential, batch, 401)
    assert _submit(client, rotated.json(), batch).json()["duplicate"] is True
    with Session(engine) as db:
        receipt, = _rows(db, TelemetryBatch, snapshot)
        observation, = _rows(db, ObservationBucket, snapshot)
        coverage, = _rows(db, CoverageBucket, snapshot)
        assert receipt.batch_id == UUID(batch["batch_id"])
        assert observation.count == coverage.seen == 1
        assert observation.project_id == coverage.project_id == UUID(snapshot["project_id"])
        assert observation.environment_id == UUID(credential["environment_id"])
        assert observation.service_id == UUID(credential["service_id"])


def test_rollups_use_utc_dates_and_empty_heartbeat_preserves_stale_hash(
    client, target, engine, monkeypatch,
):
    tenant, snapshot, credential = target
    now = datetime(2026, 12, 7, 0, 3, tzinfo=UTC)
    _set_ingest_clock(monkeypatch, now)
    offset = timezone(timedelta(hours=5, minutes=30))
    first, middle, last = (now - timedelta(minutes=minutes) for minutes in (10, 9, 8))
    batch = _batch(snapshot, at=now - timedelta(minutes=1))
    item = batch["observations"][0]
    batch["observations"] = [
        item | {"observed_at": instant.astimezone(offset).isoformat()}
        for instant in (last, middle, now - timedelta(minutes=2))
    ]
    batch["coverage"] = {"seen": 4, "unresolved": 1, "dropped": 3,
                         "gaps": {"unsupported_scope": 1}}
    assert _submit(client, credential, batch).json()["snapshot_matches_baseline"]

    _snapshot(client, tenant, "email_address")
    late_batch = _batch(snapshot, at=now - timedelta(minutes=2))
    late_batch["observations"][0]["observed_at"] = first.isoformat()
    assert not _submit(client, credential, late_batch).json()["snapshot_matches_baseline"]
    heartbeat = _batch(snapshot, at=now, heartbeat=True)
    result = _submit(client, credential, heartbeat).json()
    assert result == {"batch_id": heartbeat["batch_id"], "duplicate": False,
                      "snapshot_matches_baseline": False}
    assert _submit(client, credential, heartbeat).json()["duplicate"] is True
    with Session(engine) as db:
        old, today = sorted(_rows(db, ObservationBucket, snapshot), key=lambda row: row.day)
        assert (old.day, old.count, old.first_observed_at, old.last_observed_at) == (
            first.date(), 3, first, last,
        )
        assert (today.day, today.count) == (now.date(), 1)
        coverage, = _rows(db, CoverageBucket, snapshot)
        assert (coverage.seen, coverage.unresolved, coverage.dropped) == (5, 1, 3)
        assert coverage.last_heartbeat_at == now
        assert coverage.snapshot_sha256 == old.snapshot_sha256 == snapshot["sha256"]


def test_invalid_batch_and_forged_scope_leave_database_unchanged(
    client, target, tenants, database_state,
):
    _, snapshot, credential = target
    _, foreign = tenants
    foreign_snapshot = _snapshot(client, foreign, "foreign_identifier")
    batch = _batch(snapshot)
    before = database_state()
    for key, value in (("org_id", foreign_snapshot["org_id"]),
                       ("service_id", foreign.inventory.service_id), ("sql", "private sql text")):
        response = _submit(client, credential, batch | {key: value}, 422)
        assert response.json()["code"] == "invalid_telemetry_batch"
        assert value not in response.text
    assert _submit(client, credential, batch | {"snapshot_sha256": "bad-hash"}, 422)
    overcount = batch | {"observations": batch["observations"] * 2}
    assert _submit(client, credential, overcount, 422).json()["code"] == "invalid_telemetry_batch"
    response = _submit(client, credential, batch | {
        "snapshot_sha256": foreign_snapshot["sha256"],
    }, 422)
    assert response.json()["code"] == "invalid_telemetry_snapshot"
    response = _submit(client, credential, batch | {"observations": [
        batch["observations"][0] | {"column": "foreign_identifier"},
    ]}, 422)
    assert response.json()["code"] == "invalid_telemetry_object"
    for delta in (-timedelta(hours=25), timedelta(minutes=10)):
        invalid_at = datetime.now(UTC) + delta
        response = _submit(client, credential, _batch(snapshot, at=invalid_at, heartbeat=True), 422)
        assert response.json()["code"] == "telemetry_time_out_of_range"
        overdue = batch["observations"][0] | {"observed_at": invalid_at.isoformat()}
        assert _submit(client, credential, batch | {"observations": [overdue]}, 422)

    assert client.post(ROUTE, json=batch).status_code == 401
    _submit(client, {"token": "invalid"}, batch, 401)
    authorized = {"Authorization": f"Bearer {credential['token']}"}
    assert client.post(ROUTE, content=b"{}", headers=authorized).status_code == 415
    response = client.post(ROUTE, content=b" " * (MAX_BATCH_BYTES + 1),
                           headers=authorized | {"Content-Type": "application/json"})
    assert response.status_code == 413
    assert database_state() == before


def test_storage_failure_rolls_back_receipt_and_observations(
    client, target, database_state, monkeypatch,
):
    _, snapshot, credential = target
    batch = _batch(snapshot)
    before = database_state()

    def unavailable(*_):
        raise ApiError(503, "test_unavailable", "Injected failure")

    with monkeypatch.context() as patches:
        patches.setattr(telemetry.ingest, "_write_coverage", unavailable)
        _submit(client, credential, batch, 503)
    assert database_state() == before
    assert _submit(client, credential, batch).json()["duplicate"] is False


def test_ingest_enforces_exact_clock_bounds(client, target, monkeypatch, database_state):
    _, snapshot, credential = target
    now = datetime(2026, 12, 7, 12, tzinfo=UTC)
    _set_ingest_clock(monkeypatch, now)
    oldest, latest = now - timedelta(hours=24), now + timedelta(minutes=5)
    for boundary in (oldest, latest):
        on_boundary = _batch(snapshot, at=boundary)
        assert _submit(client, credential, on_boundary).json()["duplicate"] is False
        assert _submit(client, credential, on_boundary).json()["duplicate"] is True

    before = database_state()
    tick = timedelta(microseconds=1)
    for outside in (oldest - tick, latest + tick):
        response = _submit(client, credential, _batch(snapshot, at=outside, heartbeat=True), 422)
        assert response.json()["code"] == "telemetry_time_out_of_range"

    for observed_at in (oldest - tick, now + tick):
        batch = _batch(snapshot, at=now)
        batch["observations"][0]["observed_at"] = observed_at.isoformat()
        assert _submit(client, credential, batch, 422).json()["code"] == (
            "telemetry_time_out_of_range"
        )
    naive = _batch(snapshot, at=now.replace(tzinfo=None), heartbeat=True)
    assert _submit(client, credential, naive, 422).json()["code"] == "invalid_telemetry_batch"
    assert database_state() == before


def test_telemetry_rate_limit_is_per_token(client, target, monkeypatch, database_state):
    tenant, snapshot, credential = target
    second = _issue(client, tenant)
    monkeypatch.setattr(client.app.state.settings, "telemetry_rate_limit", 1)
    _submit(client, credential, _batch(snapshot, heartbeat=True))
    before = database_state()
    response = _submit(client, credential, _batch(snapshot, heartbeat=True), 429)
    assert 1 <= int(response.headers["Retry-After"]) <= 60
    assert database_state() == before
    _submit(client, second, _batch(snapshot, heartbeat=True))
