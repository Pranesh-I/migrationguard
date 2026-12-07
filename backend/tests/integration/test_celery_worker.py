import base64
import json
import os
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

import pytest
from redis import Redis

from app.jobs.celery_app import BROKER_KEY_PREFIX, DATABASE_SMOKE_TASK, celery_app
from tests.integration.test_inventory_models import db as db
from tests.integration.test_inventory_models import inventory as inventory
from tests.integration.test_job_models import queued_job as queued_job

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.name != "posix", reason="Celery prefork requires a POSIX test host"),
]


def _wait_for_read(process, log, job_id):
    expected = f"worker_database_smoke job_id={job_id} found=True"
    deadline = monotonic() + 25
    while monotonic() < deadline:
        output = log.read_text(encoding="utf-8")
        if any(expected in line and "ForkPoolWorker-" in line for line in output.splitlines()):
            return
        if process.poll() is not None:
            break
        sleep(0.1)
    pytest.fail(f"Prefork worker did not read the queued job:\n{output}")


def test_postfork_worker_reads_a_job_from_a_json_uuid_message(
    db, queued_job, platform_database, tmp_path,
):
    job, _ = queued_job
    job_id = str(job.id)
    db.commit()
    assert (broker_url := os.getenv("TEST_REDIS_URL")), "TEST_REDIS_URL is required"
    queue = f"migrationguard.test.{uuid4().hex}"
    message_list = BROKER_KEY_PREFIX + queue
    worker_env = os.environ | {
        "CELERY_BROKER_URL": broker_url,
        "DATABASE_URL": platform_database.runtime.render_as_string(hide_password=False),
    }

    log = tmp_path / "worker.log"
    with Redis.from_url(broker_url) as broker, log.open("w", encoding="utf-8") as output:
        try:
            with celery_app.connection_for_write(broker_url) as connection:
                celery_app.send_task(DATABASE_SMOKE_TASK, args=[job_id], queue=queue,
                                     connection=connection)
            messages = broker.lrange(message_list, 0, -1)
            assert len(messages) == 1
            message = json.loads(messages[0])
            assert message["content-type"] == "application/json"
            args, kwargs, _ = json.loads(base64.b64decode(message["body"]))
            assert args == [job_id] and kwargs == {}

            with subprocess.Popen(
                [sys.executable, "-m", "celery", "-A", "app.jobs.celery_app:celery_app", "worker",
                 "--pool=prefork", "--concurrency=1", f"--queues={queue}", "--loglevel=INFO",
                 "--without-mingle", "--without-gossip", "--without-heartbeat"],
                env=worker_env, stdout=output, stderr=subprocess.STDOUT,
            ) as worker:
                try:
                    _wait_for_read(worker, log, job_id)
                finally:
                    if worker.poll() is None:
                        worker.terminate()
                        try:
                            worker.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            worker.kill()
                            worker.wait(timeout=5)
            assert broker.llen(message_list) == 0
        finally:
            broker.delete(message_list, f"{BROKER_KEY_PREFIX}_kombu.binding.{queue}")
