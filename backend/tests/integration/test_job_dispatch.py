import base64
import json
import logging
import os
import socket
from datetime import timedelta

import pytest
from redis import Redis
from sqlalchemy import func, select

from app.db.models import AnalysisJob, OutboxEvent
from app.db.session import Database
from app.jobs.celery_app import ANALYSIS_QUEUE, BROKER_KEY_PREFIX
from app.jobs.dispatcher import ANALYSIS_TASK, BrokerUnavailable, DispatchCounts, dispatch_once
from app.jobs.reconciler import (
    MAX_JOB_ATTEMPTS,
    QUEUED_STALE_AFTER,
    ReconcileCounts,
    reconcile_once,
)
from tests.conftest import disposable_platform_database
from tests.integration.test_inventory_models import add
from tests.integration.test_inventory_models import db as db
from tests.integration.test_inventory_models import inventory as inventory
from tests.integration.test_job_models import _job
from tests.integration.test_job_models import queued_job as queued_job

pytestmark = pytest.mark.integration


@pytest.fixture
def platform_database():
    # The dispatcher scans globally, so no other test can leave dispatchable rows here.
    with disposable_platform_database() as platform:
        yield platform


@pytest.fixture
def database(platform_database):
    store = Database(platform_database.runtime)
    try:
        yield store
    finally:
        store.close()


def _events(db, job_id):
    return db.scalars(
        select(OutboxEvent).where(OutboxEvent.job_id == job_id).order_by(OutboxEvent.sequence)
    ).all()


def _assert_job_message(payload, job_id):
    message = json.loads(payload)
    assert message["content-type"] == "application/json"
    assert message["headers"]["task"] == ANALYSIS_TASK
    args, kwargs, _ = json.loads(base64.b64decode(message["body"]))
    assert args == [str(job_id)] and kwargs == {}


def test_broker_outage_and_lost_publication_recover(
    db, queued_job, database, monkeypatch, caplog,
):
    job, _ = queued_job
    job_id = job.id
    db.commit()
    assert (broker_url := os.getenv("TEST_REDIS_URL")), "TEST_REDIS_URL is required"
    # Bind without listening so the broker port consistently refuses connections.
    with socket.socket() as unavailable, caplog.at_level(logging.INFO):
        unavailable.bind(("127.0.0.1", 0))
        port = unavailable.getsockname()[1]
        monkeypatch.setenv("CELERY_BROKER_URL", f"redis://127.0.0.1:{port}/0")
        assert dispatch_once(database) == DispatchCounts(broker_failures=1)
    assert "broker_failures=1" in caplog.text

    with database.session() as check:
        event, = _events(check, job_id)
        assert event.sent_at is None and event.lease_token is None
        assert event.dispatch_attempts == 1 and event.available_at > event.created_at
        assert dispatch_once(database) == DispatchCounts()
        event.available_at = check.scalar(select(func.statement_timestamp())) - timedelta(seconds=1)

    monkeypatch.setenv("CELERY_BROKER_URL", broker_url)
    queue = BROKER_KEY_PREFIX + ANALYSIS_QUEUE
    with Redis.from_url(broker_url) as redis:
        assert dispatch_once(database) == DispatchCounts(sent=1)
        _assert_job_message(redis.lpop(queue), job_id)
        # Removing the first message simulates broker loss after the outbox was marked sent.
        with database.session() as check:
            event, = _events(check, job_id)
            assert event.sent_at is not None and event.dispatch_attempts == 2
            assert reconcile_once(database) == ReconcileCounts()
            old = event.sent_at - QUEUED_STALE_AFTER - timedelta(seconds=1)
            event.sent_at = old
            check.get(AnalysisJob, job_id).updated_at = old

        assert reconcile_once(database) == ReconcileCounts(republished=1)
        assert reconcile_once(database) == ReconcileCounts()
        assert dispatch_once(database) == DispatchCounts(sent=1)
        _assert_job_message(redis.lpop(queue), job_id)
        with database.session() as check:
            assert [(row.sequence, row.sent_at is not None) for row in _events(check, job_id)] == [
                (0, True), (1, True),
            ]


def test_dispatch_uses_skip_locked_and_commits_the_lease_before_publish(db, queued_job, database):
    job, _ = queued_job
    job_id = job.id
    db.commit()

    with database.session() as blocker:
        locked = blocker.scalar(
            select(OutboxEvent).where(OutboxEvent.job_id == job_id).with_for_update()
        )
        assert dispatch_once(database, lambda _: pytest.fail("claimed a locked row")) == (
            DispatchCounts()
        )
        assert locked.lease_token is None

    def publish(identifier):
        assert identifier == job_id
        with database.session() as observer:
            event, = _events(observer, job_id)
            assert event.lease_token is not None and event.sent_at is None
        assert dispatch_once(database, lambda _: pytest.fail("claimed a live lease")) == (
            DispatchCounts()
        )

    assert dispatch_once(database, publish) == DispatchCounts(sent=1)


def test_an_expired_publisher_cannot_overwrite_the_reclaimed_event(db, queued_job, database):
    job, _ = queued_job
    job_id = job.id
    db.commit()

    delivered = []

    def slow_publish(identifier):
        delivered.append(identifier)
        with database.session() as other:
            event, = _events(other, job_id)
            event.lease_expires_at = other.scalar(select(func.statement_timestamp()))
        assert dispatch_once(database, delivered.append) == DispatchCounts(sent=1)

    assert dispatch_once(database, slow_publish) == DispatchCounts(lease_lost=1)
    assert delivered == [job_id, job_id]
    with database.session() as check:
        event, = _events(check, job_id)
        assert event.sent_at is not None and event.lease_token is None
        assert event.dispatch_attempts == 2


def test_reconciliation_preserves_backoff_and_recovers_or_exhausts_expired_jobs(
    db, queued_job, database,
):
    queued, frozen = queued_job
    now = db.scalar(select(func.statement_timestamp()))
    queued.updated_at = now - QUEUED_STALE_AFTER - timedelta(seconds=1)
    pending, = _events(db, queued.id)
    pending.available_at = now + timedelta(seconds=30)

    def running(attempt, expiry):
        job = _job(
            frozen, queued.requested_by, state="RUNNING", phase="parse", attempt=attempt,
            lease_expires_at=expiry, heartbeat_at=now,
        )
        add(db, job)
        return job.id

    old = now - timedelta(seconds=1)
    expired = running(1, old)
    exhausted = running(MAX_JOB_ATTEMPTS, old)
    live = running(1, now + timedelta(minutes=2))
    queued_id = queued.id
    db.commit()

    assert reconcile_once(database) == ReconcileCounts(requeued=1, failed=1)
    assert reconcile_once(database) == ReconcileCounts()
    with database.session() as check:
        waiting = check.get(AnalysisJob, queued_id)
        retry = check.get(AnalysisJob, expired)
        terminal = check.get(AnalysisJob, exhausted)
        assert waiting.state == "QUEUED" and len(_events(check, queued_id)) == 1
        assert (retry.state, retry.attempt, retry.phase, retry.lease_expires_at) == (
            "QUEUED", 1, "parse", None,
        )
        assert retry.error_code == "lease_expired" and len(_events(check, expired)) == 1
        assert terminal.state == "FAILED" and terminal.error_code == "attempts_exhausted"
        assert terminal.finished_at is not None and not _events(check, exhausted)
        assert check.get(AnalysisJob, live).state == "RUNNING"


def test_broker_backoff_stops_growing(db, queued_job, database):
    job, _ = queued_job
    job_id = job.id
    event, = _events(db, job_id)
    event.dispatch_attempts = 24
    db.commit()

    def unavailable(_job_id):
        raise BrokerUnavailable("simulated broker failure")

    assert dispatch_once(database, unavailable) == DispatchCounts(broker_failures=1)
    with database.session() as check:
        event, = _events(check, job_id)
        now = check.scalar(select(func.statement_timestamp()))
        assert event.dispatch_attempts == 25 and event.sent_at is None
        assert timedelta(seconds=50) < event.available_at - now <= timedelta(seconds=60)
