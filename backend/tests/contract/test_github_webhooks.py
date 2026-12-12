import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.api.webhooks import MAX_GITHUB_WEBHOOK_BYTES
from app.core.settings import Settings
from app.db.models import GitHubDelivery, GitHubDeliveryOutbox
from app.main import create_app

PATH = "/api/v1/webhooks/github"
SECRET = "test-github-webhook-secret"
APP = 101


def signed(body, delivery_id=None, kind="pull_request"):
    return {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": "sha256=" + hmac.digest(SECRET.encode(), body, "sha256").hex(),
        "X-GitHub-Delivery": str(delivery_id or uuid4()),
        "X-GitHub-Event": kind,
    }


def pull_request(action="opened"):
    return {
        "action": action, "installation": {"id": 31}, "repository": {"id": 37},
        "pull_request": {
            "number": 81, "base": {"sha": "a" * 40, "ref": "main", "repo": {"id": 37}},
            "head": {"sha": "b" * 40, "repo": {"id": 37}},
            "body": "private PR text",
        },
        "ignored_marker": str(uuid4()),
    }


def encode(payload):
    return json.dumps(payload, separators=(",", ":")).encode()


@pytest.fixture
def webhook_app():
    settings = Settings(github_webhook_secret=SECRET, github_app_id=APP)
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.mark.unit
def test_signature_checked_before_parsing_and_duplicate_headers_rejected(webhook_app):
    body = b"not valid JSON"
    headers = signed(body)
    assert webhook_app.post(PATH, content=body + b"!", headers=headers).status_code == 401
    assert webhook_app.post(PATH, content=body, headers=headers).status_code == 422
    assert webhook_app.post(PATH, content=body).status_code == 401
    duplicated = list(headers.items()) + [("X-Hub-Signature-256", headers["X-Hub-Signature-256"])]
    assert webhook_app.post(PATH, content=body, headers=duplicated).status_code == 401
    duplicate_id = list(headers.items()) + [("X-GitHub-Delivery", headers["X-GitHub-Delivery"])]
    assert webhook_app.post(PATH, content=body, headers=duplicate_id).status_code == 422


@pytest.mark.unit
def test_probe_ignores_unsupported_events_and_checks_bounded_intake(webhook_app):
    ping = b"{}"
    response = webhook_app.post(PATH, content=ping, headers=signed(ping, kind="ping"))
    assert response.status_code == 204
    body = encode(pull_request("edited"))
    assert webhook_app.post(PATH, content=body, headers=signed(body)).status_code == 204
    foreign_check = encode({
        "action": "rerequested", "installation": {"id": 31}, "repository": {"id": 37},
        "check_run": {"id": 41, "head_sha": "a" * 40, "app": {"id": APP + 1}},
    })
    assert webhook_app.post(
        PATH, content=foreign_check, headers=signed(foreign_check, kind="check_run"),
    ).status_code == 204
    large = b" " * (MAX_GITHUB_WEBHOOK_BYTES + 1)
    assert webhook_app.post(PATH, content=large, headers=signed(large)).status_code == 413
    assert webhook_app.post(
        PATH, content=body, headers=signed(body) | {"Content-Type": "text/plain"},
    ).status_code == 415
    assert webhook_app.post(
        PATH, content=body, headers=signed(body) | {"X-GitHub-Delivery": "invalid"},
    ).status_code == 422
    with TestClient(create_app(Settings(github_webhook_secret=None))) as disabled:
        assert disabled.post(PATH, content=body, headers=signed(body)).status_code == 503


@pytest.fixture
def persisted_webhooks(platform_database):
    settings = Settings(
        github_webhook_secret=SECRET, github_app_id=APP,
        database_url=platform_database.runtime.render_as_string(hide_password=False),
        dependency_timeout_seconds=10,
    )
    engine = create_engine(platform_database.runtime, hide_parameters=True)
    try:
        with TestClient(create_app(settings), raise_server_exceptions=False) as client:
            yield client, engine
    finally:
        engine.dispose()


@pytest.mark.integration
def test_concurrent_and_replayed_deliveries_queue_once(persisted_webhooks, caplog):
    client, engine = persisted_webhooks
    delivery_id = uuid4()
    body = encode(pull_request("synchronize"))
    headers = signed(body, delivery_id)
    def send():
        return client.post(PATH, content=body, headers=headers)

    with caplog.at_level("INFO", logger="app.api.webhooks"), ThreadPoolExecutor(2) as executor:
        deliveries = [executor.submit(send) for _ in range(2)]
        outcomes = [delivery.result() for delivery in deliveries]
    assert [item.status_code for item in outcomes] == [202, 202]
    assert {item.json()["status"] for item in outcomes} == {"accepted", "duplicate"}
    alternate_id = uuid4()
    replay = client.post(PATH, content=body, headers=signed(body, alternate_id))
    assert replay.json()["status"] == "duplicate"
    changed = body.replace(b"private PR text", b"tampered text")
    assert client.post(PATH, content=changed, headers=headers).status_code == 401
    assert client.post(PATH, content=changed, headers=signed(changed, delivery_id)).json()[
        "status"
    ] == "duplicate"
    with Session(engine) as db:
        delivery = db.get(GitHubDelivery, delivery_id)
        assert delivery.body_sha256 == sha256(body).hexdigest()
        assert delivery.context == {
            "pull_request_number": 81, "base_ref": "main", "base_sha": "a" * 40,
            "head_sha": "b" * 40, "head_repository_id": 37,
        }
        assert (delivery.event, delivery.action) == ("pull_request", "synchronize")
        assert db.get(GitHubDeliveryOutbox, delivery_id).processed_at is None
        assert db.get(GitHubDelivery, alternate_id) is None
        assert db.get(GitHubDeliveryOutbox, alternate_id) is None
    assert str(delivery_id) in caplog.text
    assert "private PR text" not in caplog.text
    assert headers["X-Hub-Signature-256"] not in caplog.text


@pytest.mark.integration
def test_outbox_failure_rolls_back_delivery_and_allows_retry(persisted_webhooks):
    client, engine = persisted_webhooks
    delivery_id = uuid4()
    body = encode({
        "action": "rerequested", "installation": {"id": 31}, "repository": {"id": 37},
        "check_run": {"id": 41, "head_sha": "a" * 40, "app": {"id": APP}},
        "ignored_marker": str(uuid4()),
    })
    headers = signed(body, delivery_id, kind="check_run")

    def fail_insert(*_):
        raise RuntimeError("test outbox failure")

    event.listen(GitHubDeliveryOutbox, "before_insert", fail_insert)
    try:
        assert client.post(PATH, content=body, headers=headers).status_code == 500
    finally:
        event.remove(GitHubDeliveryOutbox, "before_insert", fail_insert)
    with Session(engine) as db:
        assert db.get(GitHubDelivery, delivery_id) is None
        assert db.get(GitHubDeliveryOutbox, delivery_id) is None
    assert client.post(PATH, content=body, headers=headers).json()["status"] == "accepted"
    with Session(engine) as db:
        assert db.get(GitHubDelivery, delivery_id).context == {
            "check_run_id": 41, "head_sha": "a" * 40,
        }
        assert db.scalar(select(GitHubDeliveryOutbox.delivery_id).where(
            GitHubDeliveryOutbox.delivery_id == delivery_id,
        )) == delivery_id
