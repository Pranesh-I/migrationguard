from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    AuditEvent,
    CoverageBucket,
    DeclaredDependency,
    Deployment,
    ObservationBucket,
    Service,
)
from tests.integration.browser import browser_headers, use_session
from tests.integration.tenants import API
from tests.integration.test_telemetry_ingest import _batch, _issue, _snapshot, _submit

pytestmark = pytest.mark.integration


def _url(tenant, suffix="dependencies"):
    return f"{API}/environments/{tenant.inventory.environment_id}/{suffix}"


def _read(client, tenant, **params):
    response = client.get(_url(tenant), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _scope(tenant, snapshot):
    return {
        "org_id": UUID(snapshot["org_id"]), "project_id": UUID(snapshot["project_id"]),
        "environment_id": UUID(snapshot["environment_id"]),
        "service_id": UUID(tenant.inventory.service_id),
    }


def _heartbeat(scope, version, sha256, at, *, seen=0, unresolved=0, dropped=0):
    return CoverageBucket(
        **scope, version=version, snapshot_sha256=sha256, day=at.date(),
        last_heartbeat_at=at, seen=seen, unresolved=unresolved, dropped=dropped,
    )


def _observed(scope, version, sha256, first, *, last=None, count=1, column="email"):
    return ObservationBucket(
        **scope, version=version, snapshot_sha256=sha256, day=first.date(),
        schema_name="public", table_name="users", column_name=column,
        operation="SELECT", kind="column", first_observed_at=first,
        last_observed_at=last or first, count=count,
    )


def test_explorer_distinguishes_cutoff_inventory_and_unknown_coverage(client, tenants, engine):
    tenant, _ = tenants
    baseline = _snapshot(client, tenant, "email")
    cutoff = datetime.now(UTC)
    scope = _scope(tenant, baseline)
    digest = baseline["sha256"]
    recent, older = cutoff - timedelta(minutes=1), cutoff - timedelta(days=16)
    with Session(engine) as db, db.begin():
        actor = UUID(tenant.admin["id"])
        old_current = db.get(Deployment, UUID(tenant.inventory.deployment_id))
        old_current.started_at = cutoff - timedelta(days=21)
        other_service = Service(
            org_id=scope["org_id"], project_id=scope["project_id"], slug="other",
        )
        db.add(other_service)
        db.flush()
        other_scope = scope | {"service_id": other_service.id}
        db.add(Deployment(
            **other_scope, asserted_by=actor, version="1.0.0",
            started_at=cutoff - timedelta(days=2),
        ))
        db.add_all([
            Deployment(**scope, asserted_by=actor, version=version, started_at=start, ended_at=end)
            for version, start, end in (
                ("retired", cutoff - timedelta(days=5), cutoff),
                ("stale", cutoff - timedelta(days=4), None),
                ("gaps", cutoff - timedelta(days=4), None),
                ("missing", cutoff - timedelta(days=4), None),
                ("future", cutoff + timedelta(seconds=1), None),
            )
        ])
        db.add_all([
            _heartbeat(scope, "1.0.0", digest, recent, seen=3),
            _heartbeat(scope, "stale", digest, cutoff - timedelta(hours=25)),
            _heartbeat(scope, "gaps", digest, recent, seen=2, unresolved=1, dropped=2),
            _heartbeat(scope, "unregistered", digest, recent, seen=1),
            _heartbeat(other_scope, "1.0.0", digest, recent, seen=99),
            _observed(scope, "1.0.0", digest, recent, count=3),
            _observed(other_scope, "1.0.0", digest, recent, count=99),
            _observed(scope, "1.0.0", digest, older, count=7),
            _observed(scope, "retired", digest, recent, count=2),
            _observed(scope, "future", digest, cutoff + timedelta(seconds=2)),
        ])

    use_session(client, tenant.viewer["token"])
    whole = _read(client, tenant, evidence_as_of=cutoff.isoformat())
    assert whole["coverage"]["status"] == "UNKNOWN"
    versions = {
        version["version"]: version for version in whole["coverage"]["versions"]
        if version["service_id"] == tenant.inventory.service_id
    }
    assert versions["1.0.0"]["status"] == "OBSERVED"
    assert versions["stale"]["reasons"] == ["stale_heartbeat"]
    assert versions["gaps"]["reasons"] == ["dropped_queries", "unresolved_queries"]
    assert versions["missing"]["reasons"] == ["missing_heartbeat"]
    assert versions["unregistered"]["reasons"] == ["missing_inventory"]
    assert "future" not in versions and "retired" not in versions
    retired = next(row for row in whole["items"] if row["version"] == "retired")
    assert retired["status"] == "historical"
    assert "future" not in {row["version"] for row in whole["items"]}

    scoped = _read(
        client, tenant, evidence_as_of=cutoff.isoformat(), version="1.0.0", schema="public",
        table="users", column="email", service_id=tenant.inventory.service_id,
    )
    assert scoped["coverage"]["status"] == "OBSERVED"
    assert [version["seen"] for version in scoped["coverage"]["versions"]] == [3]
    assert [(row["status"], row["count"]) for row in scoped["items"]] == [
        ("current", 3), ("historical", 7),
    ]
    assert scoped["items"][1]["reason"] == "outside_observation_window"
    unused = _read(client, tenant, version="1.0.0", column="nonexistent")
    assert unused["items"] == [] and unused["coverage"]["status"] == "OBSERVED"


def test_pinned_baseline_and_partial_day_evidence(client, tenants, engine):
    tenant, _ = tenants
    old = _snapshot(client, tenant, "email")
    old_cutoff = datetime.now(UTC)
    new = _snapshot(client, tenant, "email_address")
    scope = _scope(tenant, old)
    before = old_cutoff
    after = old_cutoff + timedelta(microseconds=1)
    with Session(engine) as db, db.begin():
        deployment = db.get(Deployment, UUID(tenant.inventory.deployment_id))
        deployment.started_at = before - timedelta(days=1)
        db.add_all([
            _observed(scope, "1.0.0", old["sha256"], before, last=after, count=2),
            _heartbeat(scope, "1.0.0", old["sha256"], before, seen=2),
        ])
    current = _read(client, tenant)
    assert current["baseline_snapshot_id"] == new["id"]
    assert "snapshot_mismatch" in current["coverage"]["reasons"]
    assert current["items"][0]["reason"] == "snapshot_mismatch"
    assert current["items"][0]["snapshot_sha256"] == old["sha256"]

    past = _read(client, tenant, evidence_as_of=old_cutoff.isoformat())
    assert past["baseline_snapshot_id"] == old["id"]
    assert "cutoff_overlap" in past["coverage"]["reasons"]
    observed, = past["items"]
    assert observed["status"] == "uncertain"
    assert observed["count"] is None and observed["last_observed_at"] is None
    pinned = _read(client, tenant, baseline_snapshot_id=old["id"])
    assert pinned["baseline_snapshot_id"] == old["id"]
    assert pinned["coverage"]["status"] == "OBSERVED"


def test_declarations_paginate_and_hide_foreign_scope(client, tenants, engine, database_state):
    tenant, foreign = tenants
    snapshot = _snapshot(client, tenant, "email")
    foreign_snapshot = _snapshot(client, foreign, "foreign_email")
    url = _url(tenant, "declared-dependencies")
    body = {
        "service_id": tenant.inventory.service_id, "version": "1.0.0",
        "schema": "public", "table": "users", "column": "email",
        "provenance": "Reviewed repository mapping",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }
    use_session(client, tenant.viewer["token"])
    before = database_state()
    assert client.post(url, headers=browser_headers(client), json=body).status_code == 403
    assert client.get(_url(foreign)).status_code == 404
    for params in (
        {"service_id": foreign.inventory.service_id},
        {"baseline_snapshot_id": foreign_snapshot["id"]},
    ):
        assert client.get(_url(tenant), params=params).status_code == 404
    assert database_state() == before

    use_session(client, tenant.admin["token"])
    assert client.post(url, json=body).status_code == 403
    before = database_state()
    response = client.post(url, headers=browser_headers(client),
                           json=body | {"service_id": foreign.inventory.service_id})
    assert response.status_code == 404
    response = client.post(url, headers=browser_headers(client), json=body | {"schema": "foreign"})
    assert response.status_code == 422
    assert database_state() == before

    first = client.post(url, headers=browser_headers(client), json=body)
    assert first.status_code == 201, first.text
    second = client.post(url, headers=browser_headers(client), json=body)
    assert second.status_code == 201, second.text
    first_row, second_row = first.json(), second.json()
    at = datetime.now(UTC)
    with Session(engine) as db, db.begin():
        expired = db.get(DeclaredDependency, UUID(first_row["id"]))
        expired.created_at, expired.expires_at = at - timedelta(days=2), at - timedelta(days=1)
        db.add(_observed(_scope(tenant, snapshot), "1.0.0", snapshot["sha256"], at))
        recorded = db.scalar(select(AuditEvent).where(
            AuditEvent.action == "dependency.declared", AuditEvent.target_id == second_row["id"],
        ))
        assert recorded.actor_user_id == UUID(tenant.admin["id"])

    params = {"limit": 1, "version": "1.0.0", "column": "email"}
    page = _read(client, tenant, **params)
    assert page["items"][0]["source"] == "observed"
    assert page["next_cursor"]
    params["evidence_as_of"] = page["evidence_as_of"]
    next_page = _read(client, tenant, **params, cursor=page["next_cursor"])
    current, = next_page["items"]
    assert (current["id"], current["status"], current["provenance"], current["declared_by"]) == (
        second_row["id"], "current", body["provenance"], tenant.admin["id"],
    )
    last = _read(client, tenant, **params, cursor=next_page["next_cursor"])
    historical, = last["items"]
    assert (historical["id"], historical["status"], historical["reason"]) == (
        first_row["id"], "historical", "declaration_expired",
    )
    assert last["next_cursor"] is None


def test_explorer_reads_ingested_observations_and_empty_heartbeats(client, tenants):
    tenant, _ = tenants
    snapshot = _snapshot(client, tenant, "email")
    credential = _issue(client, tenant)

    empty = _batch(snapshot, heartbeat=True) | {"version": "1.0.0"}
    _submit(client, credential, empty)
    available = _read(client, tenant, version="1.0.0")
    assert available["coverage"]["status"] == "OBSERVED"
    assert available["items"] == []

    batch = _batch(snapshot) | {"version": "1.0.0"}
    _submit(client, credential, batch)
    observed = _read(client, tenant, version="1.0.0", column="email")
    item, = observed["items"]
    assert (item["status"], item["snapshot_sha256"], item["count"]) == (
        "current", snapshot["sha256"], 1,
    )


def test_empty_column_results_still_account_for_older_live_versions(client, tenants, engine):
    tenant, _ = tenants
    snapshot = _snapshot(client, tenant, "email")
    credential = _issue(client, tenant)
    now = datetime.now(UTC)
    scope = _scope(tenant, snapshot)
    with Session(engine) as db, db.begin():
        old = db.get(Deployment, UUID(tenant.inventory.deployment_id))
        old.started_at = now - timedelta(days=45)
        db.add(Deployment(
            **scope, version="2.0.0", started_at=now - timedelta(hours=1),
            asserted_by=UUID(tenant.admin["id"]),
        ))
        db.add(_heartbeat(scope, "1.0.0", snapshot["sha256"], now - timedelta(hours=25)))

    _submit(client, credential, _batch(snapshot, heartbeat=True) | {"version": "2.0.0"})
    object_filter = {"schema": "public", "table": "users", "column": "email"}
    stale = _read(client, tenant, **object_filter)
    assert stale["items"] == [] and stale["coverage"]["status"] == "UNKNOWN"
    versions = {row["version"]: row for row in stale["coverage"]["versions"]}
    assert versions["1.0.0"]["reasons"] == ["stale_heartbeat"]
    assert versions["2.0.0"]["status"] == "OBSERVED"

    _submit(client, credential, _batch(snapshot, heartbeat=True) | {"version": "1.0.0"})
    healthy = _read(client, tenant, **object_filter)
    assert healthy["items"] == [] and healthy["coverage"]["status"] == "OBSERVED"
    assert len(healthy["coverage"]["versions"]) == 2

    gap = _batch(snapshot, heartbeat=True) | {
        "version": "1.0.0",
        "coverage": {"seen": 1, "unresolved": 1, "dropped": 1, "gaps": {"unknown_column": 1}},
    }
    _submit(client, credential, gap)
    incomplete = _read(client, tenant, **object_filter)
    assert incomplete["items"] == [] and incomplete["coverage"]["status"] == "UNKNOWN"
    assert incomplete["coverage"]["reasons"] == ["dropped_queries", "unresolved_queries"]
    healthy_version = _read(client, tenant, version="2.0.0", **object_filter)
    assert healthy_version["items"] == [] and healthy_version["coverage"]["status"] == "OBSERVED"


def test_fresh_heartbeat_without_baseline_context_is_unknown(client, tenants):
    tenant, _ = tenants
    snapshot = _snapshot(client, tenant, "email", select_baseline=False)
    credential = _issue(client, tenant)
    heartbeat = _batch(snapshot, heartbeat=True) | {"version": "1.0.0"}
    assert _submit(client, credential, heartbeat).json()["snapshot_matches_baseline"] is False
    missing = _read(client, tenant, version="1.0.0", column="email")
    assert missing["items"] == [] and missing["coverage"]["status"] == "UNKNOWN"
    assert missing["coverage"]["reasons"] == ["missing_baseline"]
    assert missing["baseline_sha256"] is None

    response = client.post(
        _url(tenant, "baseline"), json={"snapshot_id": snapshot["id"]},
        headers=browser_headers(client),
    )
    assert response.status_code == 200, response.text
    pinned = _read(client, tenant, version="1.0.0", column="email")
    assert pinned["items"] == [] and pinned["coverage"]["status"] == "OBSERVED"
    assert pinned["baseline_sha256"] == snapshot["sha256"]
