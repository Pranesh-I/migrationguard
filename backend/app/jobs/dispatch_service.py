"""Run analysis outbox publishing and periodic reconciliation."""

import logging
from signal import SIGINT, SIGTERM, signal
from threading import Event
from time import monotonic

from app.core.settings import Settings, postgres_url
from app.db.session import Database
from app.jobs.celery_app import celery_app
from app.jobs.dispatcher import ANALYSIS_TASK, dispatch_once
from app.jobs.reconciler import reconcile_once

logger = logging.getLogger(__name__)
RECONCILE_INTERVAL_SECONDS = 30


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    if ANALYSIS_TASK not in celery_app.tasks:
        logger.error("Register the analysis task before starting its dispatcher")
        return 1
    settings = Settings()
    if settings.database_url is None or settings.celery_broker_url is None:
        logger.error("DATABASE_URL and CELERY_BROKER_URL are required for the dispatcher")
        return 1

    stop = Event()
    for signum in (SIGINT, SIGTERM):
        signal(signum, lambda *_args: stop.set())

    database = Database(postgres_url(settings.database_url), settings.dependency_timeout_seconds)
    next_reconcile = 0.0
    try:
        while not stop.is_set():
            if monotonic() >= next_reconcile:
                reconcile_once(database)
                next_reconcile = monotonic() + RECONCILE_INTERVAL_SECONDS
            dispatch_once(database)
            stop.wait(1)
    finally:
        database.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
