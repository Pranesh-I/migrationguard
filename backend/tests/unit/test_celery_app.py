from uuid import uuid4

import pytest
from celery.exceptions import Reject

from app.jobs.celery_app import celery_app, database_smoke, worker_database

pytestmark = pytest.mark.unit


def test_worker_delivery_and_serialization_defaults():
    config = celery_app.conf
    assert config.task_serializer == config.result_serializer == "json"
    assert config.accept_content == config.result_accept_content == ["json"]
    assert config.task_ignore_result and config.task_acks_late
    assert config.worker_prefetch_multiplier == 1
    assert (
        0 < config.task_soft_time_limit < config.task_time_limit
        < config.broker_transport_options["visibility_timeout"]
    )


def test_database_is_only_available_after_worker_process_initialization():
    with pytest.raises(RuntimeError, match="initialized child process"):
        worker_database()


@pytest.mark.parametrize("job_id", ["invalid", "x" * 36, {"job_id": str(uuid4())}])
def test_database_smoke_rejects_non_uuid_payloads(job_id):
    with pytest.raises(Reject) as error:
        database_smoke.run(job_id)
    assert error.value.requeue is False
