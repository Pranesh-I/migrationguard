import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Barrier, local
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.analysis.rules import RULE_CATALOG_VERSION
from app.db.models import (
    AnalysisEvidenceSnapshot,
    AnalysisJob,
    ApprovedFixtureRecipe,
    AuditEvent,
    OutboxEvent,
)
from app.jobs import submit
from tests.integration.browser import browser_headers, use_session
from tests.integration.test_migration_bundles import FILES, upload
from tests.integration.test_snapshots import manifest, post, scope

pytestmark = pytest.mark.integration


def _sha256(document):
    return sha256(json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()).hexdigest()


def _submit(client, migration, *, key=None, body=None):
    headers = browser_headers(client)
    if key is not None:
        headers["Idempotency-Key"] = key
    return client.post(f"/api/v1/migrations/{migration['id']}/analyses", json=body, headers=headers)


def _baseline(client, owner, *, name="public"):
    base = post(client, scope(owner) + "/snapshots", manifest(schema=name), 201).json()
    post(client, scope(owner) + "/baseline", {"snapshot_id": base["id"]}, 200)
    return base


def test_submission_freezes_inputs_and_replays_after_baseline_changes(
    client, tenants, engine, platform_database,
):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    first = _baseline(client, owner)
    recipe = {"id": uuid4(), "recipe_key": "shopsphere-v1"}
    owner_engine = create_engine(platform_database.migration, hide_parameters=True)
    try:
        with Session(owner_engine) as db, db.begin():
            db.add(ApprovedFixtureRecipe(
                **recipe, org_id=UUID(first["org_id"]), project_id=UUID(first["project_id"]),
                environment_id=UUID(first["environment_id"]),
            ))
    finally:
        owner_engine.dispose()
    migration = upload(client, owner, FILES, recipe_id=str(recipe["id"]))
    other_migration = upload(client, owner, FILES[:1])
    post(client, scope(owner) + "/declared-dependencies", {
        "service_id": owner.inventory.service_id, "version": "1.0.0",
        "schema": "public", "table": "users", "column": "email",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "provenance": "test declaration",
    }, 201)

    use_session(client, owner.developer["token"])
    created = _submit(client, migration, key="first-try")
    assert created.status_code == 202, created.text
    job_id = UUID(created.json()["job_id"])
    assert created.headers["Location"] == created.json()["status_url"] == f"/api/v1/jobs/{job_id}"

    use_session(client, owner.admin["token"])
    second = _baseline(client, owner)
    assert first["id"] != second["id"]
    replay = _submit(client, migration, key="first-try", body={})
    assert replay.status_code == 202 and replay.json() == created.json()
    for changed in (
        _submit(client, migration, key="first-try", body={"baseline_snapshot_id": second["id"]}),
        _submit(client, migration, key="first-try", body={"rerun_generation": 1}),
        _submit(client, other_migration, key="first-try"),
    ):
        assert changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"

    rerun = _submit(client, migration, key="rerun", body={"rerun_generation": 1})
    assert rerun.status_code == 202 and rerun.json() != created.json()
    with Session(engine) as db:
        job = db.get(AnalysisJob, job_id)
        prior = db.get(AnalysisEvidenceSnapshot, job.evidence_snapshot_id)
        assert (job.state, job.rerun_generation, job.requested_by) == (
            "QUEUED", 0, UUID(owner.developer["id"]),
        )
        assert str(prior.migration_id) == migration["id"]
        assert str(prior.baseline_id) == first["id"]
        assert prior.evidence["baseline_sha256"] == first["sha256"]
        assert prior.evidence["items"][0]["column_name"] == "email"
        assert prior.evidence["fixture_revision"] == {
            "recipe_id": str(recipe["id"]), "recipe_key": recipe["recipe_key"],
        }
        assert prior.fixture_sha256 == _sha256(prior.evidence["fixture_revision"])
        assert prior.rules_version == RULE_CATALOG_VERSION and prior.engine_version
        assert prior.sha256 == _sha256(prior.evidence)
        assert job.input_key == _sha256({
            "environment_id": str(job.environment_id), "migration_sha256": migration["sha256"],
            "baseline_snapshot_id": first["id"], "baseline_sha256": first["sha256"],
            "fixture_sha256": prior.fixture_sha256, "evidence_sha256": prior.sha256,
            "rules_version": prior.rules_version, "engine_version": prior.engine_version,
            "rerun_generation": 0,
        })
        event = db.scalars(select(OutboxEvent).where(OutboxEvent.job_id == job.id)).one()
        assert (event.kind, event.sent_at) == ("ANALYSIS_QUEUED", None)
        newer = db.get(AnalysisJob, UUID(rerun.json()["job_id"]))
        pinned = db.get(AnalysisEvidenceSnapshot, newer.evidence_snapshot_id)
        assert newer.rerun_generation == 1 and newer.input_key != job.input_key
        assert str(pinned.baseline_id) == second["id"]
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.target_id == str(job.id), AuditEvent.action == "analysis.submitted",
        )) == 1


def test_submission_permissions_and_invalid_requests(client, tenants, database_state):
    owner, outsider = tenants
    use_session(client, outsider.admin["token"])
    foreign_baseline = _baseline(client, outsider)
    use_session(client, owner.admin["token"])
    migration = upload(client, owner, FILES)
    before = database_state()
    response = _submit(client, migration)
    assert response.status_code == 409 and response.json()["code"] == "baseline_required"
    response = _submit(client, migration, body={"baseline_snapshot_id": foreign_baseline["id"]})
    assert response.status_code == 404
    assert _submit(client, migration, key="a" * 256).status_code == 422
    assert _submit(client, migration, body={"rerun_generation": -1}).status_code == 422
    assert client.post(f"/api/v1/migrations/{migration['id']}/analyses").status_code == 403
    for actor, status in ((owner.viewer, 403), (outsider.admin, 404), (None, 401)):
        use_session(client, actor["token"] if actor else None)
        assert _submit(client, migration).status_code == status
    assert database_state() == before

    use_session(client, owner.admin["token"])
    baseline = post(client, scope(owner) + "/snapshots", manifest(), 201).json()
    accepted = _submit(client, migration, body={"baseline_snapshot_id": baseline["id"]})
    assert accepted.status_code == 202, accepted.text


def test_concurrent_retries_return_one_job_and_outbox_event(client, tenants, engine, monkeypatch):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    migration = upload(client, owner, FILES)
    headers = browser_headers(client) | {"Idempotency-Key": "concurrent"}
    barrier = Barrier(2, timeout=5)
    thread = local()
    get_bundle = submit.migrations.get_bundle

    def sync_initial_reads(*args):
        row = get_bundle(*args)
        # Both transactions establish their snapshots before either inserts the job.
        if not getattr(thread, "started", False):
            thread.started = True
            barrier.wait()
        return row

    monkeypatch.setattr(submit.migrations, "get_bundle", sync_initial_reads)

    def send():
        return client.post(f"/api/v1/migrations/{migration['id']}/analyses", headers=headers)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = list(workers.map(lambda _: send(), range(2)))
    assert first.status_code == second.status_code == 202, (first.text, second.text)
    assert first.json() == second.json()
    with Session(engine) as db:
        job = db.get(AnalysisJob, UUID(first.json()["job_id"]))
        assert db.scalar(select(func.count()).select_from(OutboxEvent).where(
            OutboxEvent.job_id == job.id,
        )) == 1
        assert db.scalar(select(func.count()).select_from(AnalysisEvidenceSnapshot).where(
            AnalysisEvidenceSnapshot.migration_id == UUID(migration["id"]),
        )) == 1


def test_outbox_insert_failure_rolls_back_submission(client, tenants, database_state, monkeypatch):
    owner, _ = tenants
    use_session(client, owner.admin["token"])
    _baseline(client, owner)
    migration = upload(client, owner, FILES)
    before = database_state()

    with monkeypatch.context() as patch:
        patch.setattr(submit, "OutboxEvent", lambda job_id, kind: OutboxEvent(
            job_id=job_id, kind="invalid-kind",
        ))
        assert _submit(client, migration, key="retry-me").status_code == 500
    assert database_state() == before
    assert _submit(client, migration, key="retry-me").status_code == 202
