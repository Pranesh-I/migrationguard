import os

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine

from app.core.settings import Settings
from app.main import create_app
from tests.integration.browser import ORIGIN


@pytest.fixture
def auth_settings(platform_database):
    broker = os.getenv("TEST_REDIS_URL")
    if not broker:
        pytest.fail("TEST_REDIS_URL is required for auth tests")
    # Counters outlive a run, so a quick rerun would start rate limited.
    with Redis.from_url(broker) as redis:
        stale = list(redis.scan_iter(match="migrationguard:auth-rate:*"))
        if stale:
            redis.delete(*stale)
    return Settings(
        database_url=platform_database.runtime.render_as_string(hide_password=False),
        celery_broker_url=broker,
        app_origin=ORIGIN,
        session_ttl_seconds=600,
        auth_rate_limit=100,
    )


@pytest.fixture
def client(auth_settings):
    with TestClient(create_app(auth_settings), base_url=ORIGIN) as browser:
        yield browser


@pytest.fixture
def engine(platform_database):
    engine = create_engine(platform_database.runtime, hide_parameters=True)
    try:
        yield engine
    finally:
        engine.dispose()
