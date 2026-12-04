from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.main import create_app

pytestmark = pytest.mark.unit


def test_liveness_and_readiness_with_unconfigured_dependencies(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CELERY_BROKER_URL", raising=False)
    with TestClient(create_app(Settings())) as client:
        response = client.get("/healthz", headers={"X-Request-ID": "untrusted"})
        readiness = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert UUID(response.headers["X-Request-ID"]).version == 4
    assert readiness.status_code == 503
    assert readiness.json() == {
        "status": "unavailable",
        "checks": {"postgresql": False, "redis": False},
    }


def test_unexpected_errors_omit_exception_details(caplog):
    app = create_app()

    @app.get("/test-error")
    def fail():
        raise RuntimeError("synthetic private error detail")

    with TestClient(app) as client:
        response = client.get("/test-error")

    assert response.status_code == 500
    assert response.json() == {
        "code": "internal_error",
        "message": "Internal server error",
        "request_id": response.headers["X-Request-ID"],
    }
    assert "synthetic private error detail" not in response.text
    assert "synthetic private error detail" not in caplog.text


def test_runtime_and_migration_users_must_differ():
    with pytest.raises(ValueError, match="distinct database users") as error:
        Settings(
            database_url="postgresql+psycopg://same:synthetic@localhost/platform",
            migration_database_url="postgresql+psycopg://same:other@localhost/platform",
        )
    assert "synthetic" not in str(error.value)
