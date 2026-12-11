import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest

from app.analysis.executable import PROFILE, RECIPES
from app.analysis.schema import canonicalize_manifest
from app.api.schemas.internal_runner import MAX_LEASE_BYTES, RehearsalOutcome
from tools.runner_controller import controller

URL = "https://broker.example"
TEST_ENV = uuid4()
CONFIG = controller.Config(URL, "test-only-secret", TEST_ENV, "example/runner@sha256:" + "a" * 64)
LEASE_URL = "/api/v1/internal/runner/leases"
SQL = "ALTER TABLE public.users ADD COLUMN note text;"
MANIFEST = {
    "manifest_version": 1, "postgres_major": 16, "unsupported_features": [],
    "schemas": [{"name": "public", "tables": [{
        "name": "users", "columns": [], "constraints": [], "indexes": [],
    }]}],
}


def lease_payload(baseline=MANIFEST, *, config=CONFIG, sql=SQL):
    return {
        "sandbox_run_id": str(uuid4()), "lease_id": str(uuid4()), "job_id": str(uuid4()),
        "environment_id": str(config.environment_id), "attempt": 1,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=72)).isoformat(),
        "profile": PROFILE.name, "image_digest": config.image_digest,
        "fixture_key": "shopsphere-v1",
        "bootstrap_sha256": RECIPES["shopsphere-v1"].bootstrap_sha256,
        "baseline_sha256": canonicalize_manifest(json.dumps(baseline).encode()).sha256,
        "baseline": baseline, "files": [{
            "sequence": 1, "path": "01-note.sql", "sql_text": sql,
            "sha256": sha256(sql.encode()).hexdigest(),
        }],
    }


def broker(lease, receipts, config=CONFIG):
    def handle(request):
        assert str(request.url).startswith(URL)
        assert request.headers["Authorization"] == f"Bearer {config.token}"
        assert request.method == "POST"
        if request.url.path == LEASE_URL:
            assert request.content == b""
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(lease).encode()))
        assert request.url.path == f"{LEASE_URL}/{lease['sandbox_run_id']}/result"
        receipts.append(json.loads(request.content))
        return httpx.Response(200)

    return httpx.Client(
        base_url=config.origin, transport=httpx.MockTransport(handle),
        headers={"Authorization": f"Bearer {config.token}"}, follow_redirects=False,
    )


def test_polls_and_returns_fenced_result(monkeypatch):
    lease = lease_payload()
    receipts = []

    def guest(parsed, image, fixture, deadline):
        assert image == CONFIG.image and str(parsed.lease_id) == lease["lease_id"]
        assert sha256(fixture).hexdigest() == lease["bootstrap_sha256"]
        assert parsed.files[0].sql_text == SQL
        assert deadline > controller.monotonic()
        return RehearsalOutcome(status="PASSED")

    monkeypatch.setattr(controller, "run_guest", guest)
    with broker(lease, receipts) as client:
        assert controller.run_once(client, CONFIG)
    [receipt] = receipts
    assert all(receipt[field] == lease[field] for field in ("job_id", "attempt", "lease_id"))
    assert receipt["result"]["status"] == "PASSED"


@pytest.mark.parametrize("damage", ["checksum", "order", "grammar", "fixture", "image", "size"])
def test_invalid_bundle_never_starts_guest(monkeypatch, damage):
    lease = lease_payload()
    if damage == "checksum":
        lease["files"][0]["sha256"] = "0" * 64
    elif damage == "order":
        lease["files"][0]["sequence"] = 2
    elif damage == "grammar":
        lease = lease_payload(sql="SELECT 1;")
    elif damage == "fixture":
        lease["bootstrap_sha256"] = "0" * 64
    elif damage == "image":
        lease["image_digest"] = "sha256:" + "0" * 64
    else:
        lease = lease_payload(sql=" " * PROFILE.max_bytes + SQL)

    def no_guest(*_):
        pytest.fail("Invalid lease reached the Docker runtime")

    monkeypatch.setattr(controller, "run_guest", no_guest)
    receipts = []
    with broker(lease, receipts) as client:
        assert controller.run_once(client, CONFIG)
    [receipt] = receipts
    assert receipt["result"]["status"] == "ERROR"
    assert receipt["result"]["error_code"] == "invalid_lease"


def test_rejects_out_of_scope_and_stale_leases(monkeypatch):
    def no_guest(*_):
        pytest.fail("Invalid fence reached the Docker runtime")

    monkeypatch.setattr(controller, "run_guest", no_guest)
    lease = lease_payload()
    receipts = []
    with broker(lease, receipts) as client:
        with pytest.raises(controller.InvalidLease):
            controller.run_once(client, replace(CONFIG, environment_id=uuid4()))
    lease["expires_at"] = datetime.now(UTC).isoformat()
    with broker(lease, receipts) as client:
        with pytest.raises(controller.InvalidLease):
            controller.run_once(client, CONFIG)
    assert receipts == []


@pytest.mark.parametrize("status", [204, 302, 200])
def test_poll_bounds_response_and_rejects_redirects(status):
    def handle(request):
        assert request.url.host == "broker.example"
        if status == 200:
            return httpx.Response(status, stream=httpx.ByteStream(b"x" * (MAX_LEASE_BYTES + 1)))
        return httpx.Response(status, headers={"Location": "https://other.example/"})

    with httpx.Client(base_url=URL, transport=httpx.MockTransport(handle)) as client:
        if status == 204:
            assert controller.poll(client) is None
        else:
            with pytest.raises((controller.InvalidLease, httpx.HTTPStatusError)):
                controller.poll(client)


def test_config_requires_https_pin_and_keeps_token_out_of_repr(monkeypatch):
    for key, value in (
        ("RUNNER_BROKER_ORIGIN", URL), ("RUNNER_TOKEN", CONFIG.token),
        ("RUNNER_ENVIRONMENT_ID", str(TEST_ENV)), ("RUNNER_GUEST_IMAGE", CONFIG.image),
    ):
        monkeypatch.setenv(key, value)
    assert controller.Config.from_env() == CONFIG
    assert CONFIG.token not in repr(controller.Config.from_env())
    with controller.broker_client(CONFIG) as client:
        assert not client.follow_redirects and not client.trust_env
    monkeypatch.setenv("RUNNER_BROKER_ORIGIN", "http://broker.example")
    with pytest.raises(ValueError):
        controller.Config.from_env()
