import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.schemas.telemetry import QueryBatch
from app.db.session import request_session
from app.main import create_app

pytestmark = pytest.mark.unit
PRIVATE = "private-password-and-sql-literal"


def batch():
    return {
        "batch_id": str(uuid4()), "sent_at": "2026-12-15T00:00:00Z", "version": "v1",
        "snapshot_sha256": "a" * 64,
        "observations": [{
            "schema": "public", "table": "users", "column": "email", "kind": "column",
            "operation": "SELECT", "observed_at": "2026-12-15T00:00:00Z", "count": 1,
        }],
        "coverage": {"seen": 1, "unresolved": 0, "dropped": 0},
    }


@pytest.mark.parametrize("level", ["batch", "observation", "coverage"])
@pytest.mark.parametrize("field", ["sql", "parameters", "password", "token"])
def test_telemetry_dto_rejects_private_payload_fields(level, field):
    payload = batch()
    target = {"batch": payload, "observation": payload["observations"][0],
              "coverage": payload["coverage"]}[level]
    target[field] = PRIVATE
    with pytest.raises(ValidationError) as rejected:
        QueryBatch.model_validate_json(json.dumps(payload))
    assert "extra_forbidden" in {error["type"] for error in rejected.value.errors()}


@pytest.mark.parametrize("change", [
    {"count": True}, {"count": 0}, {"count": 1_000_001},
    {"kind": "relation"}, {"kind": "positional_insert", "column": ""},
])
def test_telemetry_dto_rejects_invalid_counts_and_shapes(change):
    payload = batch()
    payload["observations"][0].update(change)
    with pytest.raises(ValidationError):
        QueryBatch.model_validate_json(json.dumps(payload))


def test_unknown_telemetry_keys_are_copy_safe_at_the_real_route():
    app = create_app()
    app.dependency_overrides[request_session] = lambda: None
    payload = batch()
    payload["coverage"][PRIVATE] = PRIVATE
    with TestClient(app) as client:
        response = client.post("/api/v1/telemetry/query-batches", json=payload)
    assert response.status_code == 422
    assert response.json() == {
        "code": "invalid_telemetry_batch", "message": "Invalid telemetry batch",
        "request_id": response.headers["X-Request-ID"],
    }
    assert PRIVATE not in response.text
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("failure", ["http", "unexpected"])
def test_failure_responses_and_logs_omit_exception_details(failure, caplog):
    app = create_app()

    @app.get("/test-failure", include_in_schema=False)
    def fail():
        if failure == "http":
            raise HTTPException(409, detail=PRIVATE)
        raise RuntimeError(PRIVATE)

    with TestClient(app) as client:
        response = client.get("/test-failure")
    assert response.status_code == (409 if failure == "http" else 500)
    assert set(response.json()) == {"code", "message", "request_id"}
    assert response.json()["request_id"] == response.headers["X-Request-ID"]
    assert response.headers["Cache-Control"] == "no-store"
    assert PRIVATE not in response.text + caplog.text
