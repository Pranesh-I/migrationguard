"""Private aggregate operational signals; no SQL, credentials, tenant names or payloads."""

import json

from redis import Redis, RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.settings import Settings, postgres_url
from app.db.session import Database

QUERY = """
SELECT
 (SELECT coalesce(extract(epoch FROM statement_timestamp()-min(created_at)),0)
  FROM analysis_jobs WHERE state='QUEUED') AS queue_oldest_seconds,
 (SELECT count(*) FROM analysis_jobs WHERE state='QUEUED') AS queued,
 (SELECT count(*) FROM analysis_jobs
  WHERE created_at>statement_timestamp()-interval '15 minutes') AS recent_jobs,
 (SELECT count(*) FROM analysis_jobs WHERE attempt>1
  AND created_at>statement_timestamp()-interval '15 minutes') AS retried_jobs,
 (SELECT count(*) FROM analysis_jobs WHERE state='RUNNING'
  AND lease_expires_at<statement_timestamp()) AS expired_leases,
 (SELECT coalesce(max(extract(epoch FROM coalesce(finished_at,statement_timestamp())-started_at)),0)
  FROM sandbox_runs WHERE status='RUNNING'
  OR started_at>statement_timestamp()-interval '15 minutes')
 AS runner_wall_seconds,
 (SELECT coalesce(extract(epoch FROM statement_timestamp()-min(o.created_at)),0)
  FROM github_check_outbox o JOIN github_pr_runs r ON r.id=o.run_id
  LEFT JOIN analysis_jobs j ON j.id=r.job_id
  WHERE o.processed_at IS NULL AND (r.job_id IS NULL OR j.state IN ('COMPLETED','FAILED')))
 AS github_publish_lag_seconds,
 (SELECT coalesce(extract(epoch FROM statement_timestamp()-min(created_at)),0)
  FROM github_delivery_outbox WHERE processed_at IS NULL) AS webhook_lag_seconds,
 (SELECT count(*) FROM deployments d WHERE ended_at IS NULL AND NOT EXISTS (
   SELECT 1 FROM coverage_buckets c WHERE c.environment_id=d.environment_id
   AND c.service_id=d.service_id AND c.version=d.version
   AND c.last_heartbeat_at>=statement_timestamp()-interval '24 hours'))
 AS versions_without_heartbeat
"""


def collect(db):
    return {
        key: max(0, float(value)) for key, value in db.execute(text(QUERY)).mappings().one().items()
    }


def main():
    database = None
    try:
        settings = Settings()
        if settings.database_url is None:
            raise ValueError("Runtime database required")
        database = Database(postgres_url(settings.database_url))
        with database.session() as db:
            result = collect(db)
        result["redis_healthy"] = False
        if settings.celery_broker_url is not None:
            try:
                with Redis.from_url(
                    settings.celery_broker_url.get_secret_value(),
                    socket_timeout=2,
                    socket_connect_timeout=2,
                ) as broker:
                    result["redis_healthy"] = broker.ping() is True
            except (RedisError, ValueError, OSError):
                pass
        print(json.dumps(result))
        return 0
    except (ValueError, SQLAlchemyError):
        print(json.dumps({"status": "unavailable"}))
        return 1
    finally:
        if database is not None:
            database.close()


if __name__ == "__main__":
    raise SystemExit(main())
