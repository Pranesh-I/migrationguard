import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from app.api.deps import current_account
from app.api.schemas.common import UtcTimestamp
from app.core.errors import ApiError
from app.core.pagination import decode_cursor, encode_cursor
from app.core.security import limit_auth, require_browser_mutation
from app.db.models import User
from app.db.session import request_session
from app.main import create_app

pytestmark = pytest.mark.unit
RESOURCE_ID = UUID("da4ebb90-80b0-4875-a46d-5a2d89d8dbaa")
PROJECT = f"/api/v1/projects/{RESOURCE_ID}"


@pytest.fixture
def client():
    app = create_app()
    # Authentication and the database are exercised in integration tests. Here
    # the real endpoints must reject bad requests before reaching their bodies.
    app.dependency_overrides[request_session] = lambda: None
    app.dependency_overrides[current_account] = lambda: User(id=RESOURCE_ID)
    app.dependency_overrides[require_browser_mutation] = lambda: None
    app.dependency_overrides[limit_auth] = lambda: None
    yield TestClient(app)


@pytest.mark.parametrize(("method", "path", "request_kwargs", "location", "code"), [
    ("GET", "/api/v1/projects/not-a-uuid", {}, ["path", "project_id"], "uuid_parsing"),
    ("GET", f"{PROJECT}/services", {"params": {"limit": 101}},
     ["query", "limit"], "less_than_equal"),
    ("GET", f"{PROJECT}/services", {"params": {"limit": 0}},
     ["query", "limit"], "greater_than_equal"),
    ("POST", f"{PROJECT}/environments", {"json": {
        "name": "Production", "target_key": "prod", "allowed_schemas": ["public"] * 257,
    }}, ["body", "allowed_schemas"], "too_long"),
    ("POST", f"{PROJECT}/services", {"json": {"slug": 123}},
     ["body", "slug"], "string_type"),
    ("POST", f"/api/v1/environments/{RESOURCE_ID}/deployments", {"json": {
        "action": "deploy", "service_id": "invalid", "version": "1.0.0",
    }}, ["body", "deploy", "service_id"], "uuid_parsing"),
])
def test_invalid_fields_match_the_documented_error_contract(
    client, method, path, request_kwargs, location, code,
):
    response = client.request(method, path, **request_kwargs)
    assert response.status_code == 422
    assert response.json() == {
        "code": "invalid_request",
        "message": "The request failed validation",
        "request_id": response.headers["X-Request-ID"],
        "field_errors": [{"location": location, "code": code}],
    }
    assert UUID(response.headers["X-Request-ID"]).version == 4
    assert response.headers["Cache-Control"] == "no-store"


def test_validation_does_not_echo_input_or_unknown_keys(client):
    response = client.post("/api/v1/auth/login", json={
        "email": "invalid-private-address", "password": "private-password-token" * 8,
        "private-extra-key": True,
    })
    assert response.status_code == 422
    assert {issue["code"] for issue in response.json()["field_errors"]} == {
        "string_pattern_mismatch", "too_long", "extra_forbidden",
    }
    for private_text in ("invalid-private-address", "private-password-token", "private-extra-key"):
        assert private_text not in response.text


def test_utc_timestamp_and_cursor_contract():
    adapter = TypeAdapter(UtcTimestamp)
    offset = datetime(2026, 12, 4, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    utc = datetime(2026, 12, 4, 12, tzinfo=UTC)
    assert adapter.validate_python(offset).tzinfo is UTC
    assert adapter.dump_python(adapter.validate_python(offset), mode="json").endswith("Z")
    with pytest.raises(ValidationError, match="timezone"):
        adapter.validate_python(offset.replace(tzinfo=None))
    assert decode_cursor(encode_cursor(offset, RESOURCE_ID)) == (utc, RESOURCE_ID)
    with pytest.raises(ApiError) as error:
        decode_cursor(f"2026-12-04T12:00:00~{RESOURCE_ID}")
    assert (error.value.status_code, error.value.code) == (422, "invalid_cursor")


def test_public_openapi_matches_the_saved_contract(client):
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    expected = json.loads(Path(__file__).with_name("openapi.json").read_text(encoding="utf-8"))
    assert response.json() == expected
    assert "HTTPValidationError" not in expected["components"]["schemas"]
    invalid = expected["paths"]["/api/v1/projects/{project_id}/services"]["get"]["responses"]["422"]
    assert invalid["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorResponse",
    }
