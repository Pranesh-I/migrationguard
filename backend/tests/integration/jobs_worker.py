"""Celery app with deterministic fault injection for the recovery integration tests."""

import os
from pathlib import Path
from time import sleep

from app.jobs import report, worker
from app.jobs.celery_app import celery_app

celery_app.conf.broker_transport_options = celery_app.conf.broker_transport_options | {
    "global_keyprefix": os.environ["TEST_JOBS_BROKER_PREFIX"],
}

if marker := os.getenv("TEST_JOBS_BLOCK_REPORT"):
    def block_report(_db, lease):
        Path(marker).write_text(str(lease.attempt), encoding="utf-8")
        while True:
            sleep(0.1)

    report.finalize = block_report

if os.getenv("TEST_JOBS_RETRY"):
    def fail_preparation(*_args):
        raise worker.RetryableJobError("private-test-diagnostic")

    worker._prepare = fail_preparation
