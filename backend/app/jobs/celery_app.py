"""Celery transport and worker process lifecycle for durable analysis jobs."""

from uuid import UUID

from celery import Celery
from celery.exceptions import Reject
from celery.signals import worker_process_init, worker_process_shutdown
from celery.utils.log import get_task_logger
from sqlalchemy import select

from app.core.settings import Settings, postgres_url
from app.db.models import AnalysisJob
from app.db.session import Database, task_session

ANALYSIS_QUEUE = "migrationguard.analysis"
BROKER_KEY_PREFIX = "migrationguard:jobs:"
ANALYSIS_TASK = "migrationguard.jobs.run_analysis"
DATABASE_SMOKE_TASK = "migrationguard.jobs.database_smoke"
VISIBILITY_TIMEOUT = 180

# Celery reads CELERY_BROKER_URL in preference to this Compose-local default.
celery_app = Celery("migrationguard", broker="redis://redis:6379/0")
celery_app.conf.update(
    imports=("app.jobs.worker",),
    task_default_queue=ANALYSIS_QUEUE,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    result_accept_content=["json"],
    task_ignore_result=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=50,
    task_time_limit=60,
    broker_connection_retry_on_startup=True,
    # Allow time for a bounded segment and broker acknowledgement after the segment.
    broker_transport_options={
        "visibility_timeout": VISIBILITY_TIMEOUT,
        "global_keyprefix": BROKER_KEY_PREFIX,
    },
    visibility_timeout=VISIBILITY_TIMEOUT,
)

logger = get_task_logger(__name__)
_worker_db: Database | None = None


@worker_process_init.connect
def _open_worker_database(**_kwargs) -> None:
    """Create each pool in the prefork child. Connections open when tasks need them."""
    global _worker_db
    settings = Settings()
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is required for the worker")
    _worker_db = Database(postgres_url(settings.database_url), settings.dependency_timeout_seconds)


@worker_process_shutdown.connect
def _close_worker_database(**_kwargs) -> None:
    global _worker_db
    if _worker_db is not None:
        _worker_db.close()
        _worker_db = None


def worker_database() -> Database:
    if _worker_db is None:
        raise RuntimeError("Worker database is only available in an initialized child process")
    return _worker_db


@celery_app.task(name=DATABASE_SMOKE_TASK)
def database_smoke(job_id: str) -> None:
    """Confirm a worker can read a durable job using only its UUID from the broker."""
    if not isinstance(job_id, str) or len(job_id) != 36:
        raise Reject("Expected a job UUID", requeue=False)
    try:
        identifier = UUID(job_id)
    except ValueError:
        raise Reject("Expected a job UUID", requeue=False) from None

    with task_session(worker_database()) as db:
        found = db.scalar(select(AnalysisJob.id).where(AnalysisJob.id == identifier)) is not None
    logger.info("worker_database_smoke job_id=%s found=%s", identifier, found)
