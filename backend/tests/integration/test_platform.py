import os
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from app.core.settings import Settings
from app.db.session import Database, task_session
from app.main import create_app

pytestmark = pytest.mark.integration


def test_migration_head_and_runtime_privileges(platform_database):
    engine = create_engine(platform_database.migration)
    try:
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT current_database()")).startswith("mg_test_")
            config = Config(Path(__file__).resolve().parents[2] / "alembic.ini")
            assert connection.scalar(
                text("SELECT version_num FROM migration_meta.alembic_version")
            ) == ScriptDirectory.from_config(config).get_current_head()
    finally:
        engine.dispose()

    database = Database(platform_database.runtime)
    try:
        with task_session(database) as first, task_session(database) as second:
            assert first is not second
            assert first.scalar(text("SELECT current_user")) == platform_database.runtime.username
        with pytest.raises(DBAPIError) as error, task_session(database) as session:
            session.execute(text("CREATE TABLE runtime_must_not_create (id integer)"))
        assert error.value.orig.sqlstate == "42501"
        assert database.ready()
    finally:
        database.close()


def test_ready_checks_postgresql_and_redis(platform_database):
    broker = os.getenv("TEST_REDIS_URL")
    if not broker:
        pytest.fail("TEST_REDIS_URL is required for integration tests")

    runtime = platform_database.runtime.render_as_string(hide_password=False)
    settings = Settings(database_url=runtime, celery_broker_url=broker)
    with TestClient(create_app(settings)) as client:
        assert client.get("/readyz").json() == {
            "status": "ready",
            "checks": {"postgresql": True, "redis": True},
        }

    missing_database = platform_database.runtime.set(database="mg_missing_database")
    outage = Settings(
        database_url=missing_database.render_as_string(hide_password=False),
        celery_broker_url=broker,
    )
    with TestClient(create_app(outage)) as client:
        response = client.get("/api/v1/readyz")
        assert client.get("/healthz").status_code == 200
    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"postgresql": False, "redis": True},
    }
    assert "mg_missing_database" not in response.text
    assert platform_database.runtime.password not in response.text
