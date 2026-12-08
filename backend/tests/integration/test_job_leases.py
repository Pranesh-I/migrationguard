from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import func, select, update

from app.db.models import AnalysisJob, OutboxEvent
from app.db.session import Database
from app.jobs import worker
from app.jobs.leases import (
    MAX_JOB_ATTEMPTS,
    Phase,
    checkpoint,
    claim_job,
    finish_attempt,
    heartbeat,
    retry_attempt,
)
from app.jobs.reconciler import reconcile_once
from tests.conftest import disposable_platform_database
from tests.integration.test_inventory_models import db as db
from tests.integration.test_inventory_models import inventory as inventory
from tests.integration.test_job_models import queued_job as queued_job

pytestmark = pytest.mark.integration


@pytest.fixture
def platform_database():
    with disposable_platform_database() as platform:
        yield platform


@pytest.fixture
def database(platform_database):
    instance = Database(platform_database.runtime)
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def job_id(db, queued_job):
    job, _ = queued_job
    identifier = job.id
    db.commit()
    return identifier


def test_concurrent_workers_get_one_lease(job_id, database):
    barrier = Barrier(2, timeout=5)

    def receive(_worker_number):
        with database.session() as db:
            barrier.wait()
            return claim_job(db, job_id, (Phase.PREPARE,))

    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = list(workers.map(receive, range(2)))
    lease, = [attempt for attempt in attempts if attempt is not None]
    assert lease.attempt == 1
    with database.session() as db:
        job = db.get(AnalysisJob, job_id)
        assert job.state == "RUNNING" and job.phase == "prepare"
        assert job.heartbeat_at < job.lease_expires_at
        previous_deadline = job.lease_expires_at
    with database.session() as db:
        assert heartbeat(db, lease)
    with database.session() as db:
        assert db.get(AnalysisJob, job_id).lease_expires_at > previous_deadline


def test_expired_and_superseded_attempts_cannot_finish(job_id, database):
    with database.session() as db:
        first = claim_job(db, job_id, (Phase.PREPARE,))
        parse = checkpoint(db, first, Phase.PARSE)
        assert parse.attempt == first.attempt
        assert not finish_attempt(db, first)
        db.execute(update(AnalysisJob).where(AnalysisJob.id == job_id).values(
            lease_expires_at=func.clock_timestamp() - timedelta(seconds=1),
        ))
    with database.session() as db:
        assert not heartbeat(db, parse)
        assert not finish_attempt(db, parse)
    assert reconcile_once(database).requeued == 1
    with database.session() as db:
        second = claim_job(db, job_id, (Phase.PARSE,))
        assert second.attempt == 2 and second.phase == Phase.PARSE
        assert not finish_attempt(db, parse)
        assert finish_attempt(db, second)
    with database.session() as db:
        assert not finish_attempt(db, second)
        assert db.get(AnalysisJob, job_id).state == "COMPLETED"


def test_failed_attempt_retries_same_phase_after_delay_and_stops_at_cap(job_id, database):
    with database.session() as db:
        lease = claim_job(db, job_id, (Phase.PREPARE,))
        lease = checkpoint(db, lease, Phase.PARSE)
        assert retry_attempt(db, lease, error_code="temporary_worker_failure")
    for attempt in range(2, MAX_JOB_ATTEMPTS + 1):
        with database.session() as db:
            assert claim_job(db, job_id, (Phase.PARSE,)) is None
            event = db.scalar(select(OutboxEvent).where(OutboxEvent.job_id == job_id)
                              .order_by(OutboxEvent.sequence.desc()).limit(1))
            assert event.available_at > db.scalar(select(func.clock_timestamp()))
            event.available_at = func.clock_timestamp() - timedelta(seconds=1)
        with database.session() as db:
            lease = claim_job(db, job_id, (Phase.PARSE,))
            assert lease.attempt == attempt and lease.phase == Phase.PARSE
            assert retry_attempt(db, lease, error_code="temporary_worker_failure")
    with database.session() as db:
        job = db.get(AnalysisJob, job_id)
        assert job.state == "FAILED" and job.finished_at is not None
        assert job.error_code == "temporary_worker_failure"
        events = db.scalars(select(OutboxEvent).where(OutboxEvent.job_id == job_id)).all()
        assert len(events) == MAX_JOB_ATTEMPTS


def test_worker_validates_frozen_inputs_and_hands_off_parse(job_id, database):
    assert worker.process_job(database, job_id)
    assert not worker.process_job(database, job_id)
    with database.session() as db:
        job = db.get(AnalysisJob, job_id)
        assert (job.state, job.phase, job.attempt) == ("QUEUED", "parse", 1)
        event = db.scalar(select(OutboxEvent).where(
            OutboxEvent.job_id == job_id, OutboxEvent.sequence == 1,
        ))
        assert event.kind == "ANALYSIS_QUEUED"


@pytest.mark.parametrize(("failure", "state", "reason"), [
    (worker.RetryableJobError, "QUEUED", "temporary_worker_failure"),
    (worker.PermanentJobError, "FAILED", "invalid_frozen_input"),
])
def test_worker_distinguishes_temporary_from_permanent_failures(
    job_id, database, monkeypatch, failure, state, reason,
):
    def fail(*_args):
        raise failure("synthetic error")

    monkeypatch.setattr(worker, "_prepare", fail)
    assert worker.process_job(database, job_id)
    with database.session() as db:
        job = db.get(AnalysisJob, job_id)
        assert (job.state, job.error_code, job.phase) == (state, reason, "prepare")
