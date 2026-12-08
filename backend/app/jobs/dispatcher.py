"""Publish due analysis outbox events with expiring, fenced claims."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import func, or_, select, update

from app.db.models import AnalysisJob, OutboxEvent
from app.db.session import Database
from app.jobs.celery_app import ANALYSIS_TASK, celery_app

ANALYSIS_EVENT_KINDS = ("ANALYSIS_QUEUED", "ANALYSIS_CONTINUATION")
DISPATCH_LEASE = timedelta(seconds=30)
DEFAULT_BATCH_SIZE = 32

logger = logging.getLogger(__name__)


class BrokerUnavailable(RuntimeError):
    """The publish did not receive a reliable acknowledgement from the broker."""


@dataclass(frozen=True, slots=True)
class DispatchCounts:
    sent: int = 0
    broker_failures: int = 0
    lease_lost: int = 0


@dataclass(frozen=True, slots=True)
class _Claim:
    event_id: UUID
    job_id: UUID
    token: UUID
    attempt: int


def publish_analysis(job_id: UUID) -> None:
    """Send a UUID-only message. PostgreSQL controls publish retry timing."""
    transport = celery_app.conf.broker_transport_options | {
        "socket_connect_timeout": 3,
        "socket_timeout": 3,
    }
    try:
        with celery_app.connection_for_write(transport_options=transport) as connection:
            celery_app.send_task(
                ANALYSIS_TASK, args=[str(job_id)], connection=connection, retry=False,
            )
    except (OperationalError, RedisError, OSError) as error:
        raise BrokerUnavailable("Analysis broker publish was not acknowledged") from error


def _claim(database: Database) -> _Claim | None:
    now = func.statement_timestamp()
    with database.session() as db:
        result = db.execute(
            select(OutboxEvent, now)
            .join(AnalysisJob, AnalysisJob.id == OutboxEvent.job_id)
            .where(
                OutboxEvent.kind.in_(ANALYSIS_EVENT_KINDS),
                OutboxEvent.sent_at.is_(None),
                OutboxEvent.available_at <= now,
                or_(OutboxEvent.lease_expires_at.is_(None), OutboxEvent.lease_expires_at <= now),
                AnalysisJob.state.in_(("QUEUED", "RUNNING")),
                AnalysisJob.static_result.is_(None),
            )
            .order_by(OutboxEvent.available_at, OutboxEvent.id)
            .limit(1)
            .with_for_update(skip_locked=True, of=OutboxEvent)
        ).one_or_none()
        if result is None:
            return None
        event, claimed_at = result
        token = uuid4()
        event.lease_token = token
        event.lease_expires_at = claimed_at + DISPATCH_LEASE
        event.dispatch_attempts += 1
        return _Claim(event.id, event.job_id, token, event.dispatch_attempts)


def _record_outcome(database: Database, claim: _Claim, *, published: bool) -> bool:
    now = func.statement_timestamp()
    with database.session() as db:
        changes = {"lease_token": None, "lease_expires_at": None}
        if published:
            changes["sent_at"] = now
        else:
            delay = timedelta(seconds=min(60, 5 * 2 ** min(claim.attempt - 1, 4)))
            changes["available_at"] = now + delay
        return db.scalar(
            update(OutboxEvent)
            .where(
                OutboxEvent.id == claim.event_id, OutboxEvent.lease_token == claim.token,
                OutboxEvent.lease_expires_at > now, OutboxEvent.sent_at.is_(None),
            )
            .values(**changes)
            .returning(OutboxEvent.id)
        ) is not None


def dispatch_once(
    database: Database, publish: Callable[[UUID], None] = publish_analysis, *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> DispatchCounts:
    """Commit each claim before I/O, and mark it sent only after publish returns."""
    sent = failures = lease_lost = 0
    for _ in range(batch_size):
        claim = _claim(database)
        if claim is None:
            break
        try:
            publish(claim.job_id)
        except BrokerUnavailable:
            failures += 1
            if not _record_outcome(database, claim, published=False):
                lease_lost += 1
            # Move this event to its next retry time; avoid hammering an unavailable broker.
            break
        if _record_outcome(database, claim, published=True):
            sent += 1
        else:
            lease_lost += 1
    if sent or failures or lease_lost:
        logger.info(
            "analysis_dispatch sent=%d broker_failures=%d lease_lost=%d",
            sent, failures, lease_lost,
        )
    return DispatchCounts(sent, failures, lease_lost)
