import os
from hashlib import sha256
from json import dumps

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine, select

from app.core.settings import Settings
from app.db.base import Base
from app.main import create_app
from tests.integration.browser import ORIGIN, browser_headers, join, register, use_session
from tests.integration.tenants import API, ENVIRONMENT, Inventory, Tenant


@pytest.fixture
def seed_inventory(client):
    def seed(admin: dict[str, str], *, slug: str = "shopsphere") -> Inventory:
        use_session(client, admin["token"])
        headers = browser_headers(client)

        def create(path, body):
            response = client.post(path, json=body, headers=headers)
            assert response.status_code == 201, response.text
            return response.json()["id"]

        project = create(f"{API}/orgs/{admin['org']}/projects", {"slug": slug})
        environment = create(f"{API}/projects/{project}/environments", ENVIRONMENT)
        service = create(f"{API}/projects/{project}/services", {"slug": "payments"})
        deployment = create(f"{API}/environments/{environment}/deployments", {
            "action": "deploy", "service_id": service, "version": "1.0.0",
        })
        return Inventory(project, environment, service, deployment)

    return seed


@pytest.fixture
def tenants(client, seed_inventory) -> tuple[Tenant, Tenant]:
    def seed(label: str) -> Tenant:
        admin = register(client, label)
        developer = join(client, admin, "developer", label=f"{label}-developer")
        viewer = join(client, admin, "viewer", label=f"{label}-viewer")
        return Tenant(admin, developer, viewer, seed_inventory(admin))

    return seed("tenant-a"), seed("tenant-b")


@pytest.fixture
def database_state(engine):
    """Fingerprint every persisted row in the disposable application database."""
    def snapshot():
        with engine.connect() as connection:
            state = {}
            for table in Base.metadata.sorted_tables:
                rows = connection.execute(select(table).order_by(*table.primary_key.columns))
                encoded = dumps([dict(row) for row in rows.mappings()], sort_keys=True, default=str)
                state[table.name] = sha256(encoded.encode()).hexdigest()
            return state

    return snapshot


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
