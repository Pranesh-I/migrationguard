import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session

from app.core.security import CSRF_HEADER, CSRF_SEED_COOKIE, SESSION_COOKIE
from app.core.settings import Settings
from app.db.models import Organization, User, UserSession
from app.main import create_app

pytestmark = pytest.mark.integration
AUTH = "/api/v1/auth"
ORIGIN = "https://migrationguard.example.test"


@pytest.fixture
def account():
    suffix = uuid4().hex
    return {
        "email": f"Engineer-{suffix}@EXAMPLE.TEST",
        "password": "synthetic test passphrase",
        "org_slug": f"team-{suffix}",
    }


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


def digest(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def browser_headers(client):
    response = client.get(f"{AUTH}/csrf")
    assert response.status_code == 200
    return {"Origin": ORIGIN, CSRF_HEADER: response.json()["csrf_token"]}


def post(client, action, *, json=None):
    return client.post(f"{AUTH}/{action}", json=json, headers=browser_headers(client))


def test_register_creates_first_admin_and_keeps_hashes_server_side(client, account, engine):
    response = post(client, "register", json=account)

    assert response.status_code == 201
    result = response.json()
    assert result["email"] == account["email"].lower()
    assert len(result["memberships"]) == 1
    assert result["memberships"][0]["role"] == "admin"
    assert result["memberships"][0]["org_slug"] == account["org_slug"]
    cookie = response.headers["set-cookie"]
    assert all(flag in cookie.lower() for flag in ("httponly", "secure", "samesite=lax"))
    assert "Max-Age=600" in cookie
    assert response.headers["cache-control"] == "no-store"
    token = client.cookies[SESSION_COOKIE]
    assert token not in response.text
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.normalized_email == result["email"]))
        assert user.password_hash.startswith("$argon2id$")
        assert PasswordHasher().verify(user.password_hash, account["password"])
        login = db.scalar(select(UserSession).where(UserSession.user_id == user.id))
        assert login.token_hash == digest(token)
        assert login.expires_at > datetime.now(UTC)
        assert user.password_hash not in response.text

    assert client.get(f"{AUTH}/me").json() == result


def test_duplicate_registration_rolls_back_user_org_and_session(client, account, engine):
    assert post(client, "register", json=account).status_code == 201
    email_taken = account | {"email": account["email"].lower(), "org_slug": f"other-{uuid4().hex}"}
    slug_taken = account | {"email": f"other-{uuid4().hex}@example.test"}

    for body in (email_taken, slug_taken):
        response = post(client, "register", json=body)
        assert response.status_code == 409
        assert response.json()["code"] == "registration_conflict"
        assert "set-cookie" not in response.headers

    with Session(engine) as db:
        assert db.scalar(select(User).where(User.normalized_email == slug_taken["email"])) is None
        assert db.scalar(
            select(Organization).where(Organization.slug == email_taken["org_slug"])
        ) is None
        user = db.scalar(select(User).where(User.normalized_email == account["email"].lower()))
        assert len(user.memberships) == 1
        assert db.scalar(
            select(func.count()).select_from(UserSession).where(UserSession.user_id == user.id)
        ) == 1


def test_login_failure_is_generic_and_preserves_current_session(client, account):
    assert post(client, "register", json=account).status_code == 201
    token = client.cookies[SESSION_COOKIE]
    bad_password = {"email": account["email"], "password": "wrong synthetic password"}
    unknown_user = bad_password | {"email": f"unknown-{uuid4().hex}@example.test"}

    failures = [post(client, "login", json=body) for body in (bad_password, unknown_user)]
    for response in failures:
        assert response.status_code == 401
        assert response.json()["code"] == "invalid_credentials"
        assert response.json()["message"] == "Invalid email or password"
        assert "set-cookie" not in response.headers
    assert client.cookies[SESSION_COOKIE] == token
    assert client.get(f"{AUTH}/me").status_code == 200


def test_login_rotates_presented_session_and_preserves_other_sessions(client, account, engine):
    registration = post(client, "register", json=account)
    assert registration.status_code == 201
    first_token = client.cookies[SESSION_COOKIE]
    client.cookies.clear()
    credentials = {"email": account["email"], "password": account["password"]}
    assert post(client, "login", json=credentials).status_code == 200
    other_token = client.cookies[SESSION_COOKIE]

    response = post(client, "login", json=credentials)
    assert response.status_code == 200
    assert response.json() == registration.json()
    assert client.cookies[SESSION_COOKIE] not in (first_token, other_token)
    assert client.get(f"{AUTH}/me").status_code == 200

    client.cookies.clear()
    rotated = client.get(f"{AUTH}/me", headers={"Cookie": f"{SESSION_COOKIE}={other_token}"})
    still_active = client.get(f"{AUTH}/me", headers={"Cookie": f"{SESSION_COOKIE}={first_token}"})
    assert rotated.status_code == 401
    assert still_active.status_code == 200
    with Session(engine) as db:
        previous = db.scalar(
            select(UserSession).where(UserSession.token_hash == digest(other_token))
        )
        assert previous.revoked_at is not None


def test_missing_malformed_and_expired_session_is_rejected(client, account, engine):
    assert client.get(f"{AUTH}/me").status_code == 401
    malformed = client.get(f"{AUTH}/me", headers={"Cookie": f"{SESSION_COOKIE}=malformed"})
    assert malformed.status_code == 401
    assert post(client, "register", json=account).status_code == 201
    token = client.cookies[SESSION_COOKIE]
    with Session(engine) as db, db.begin():
        db.execute(
            update(UserSession)
            .where(UserSession.token_hash == digest(token))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    response = client.get(f"{AUTH}/me")
    assert response.status_code == 401
    assert response.json()["code"] == "invalid_session"
    credentials = {"email": account["email"], "password": account["password"]}
    assert post(client, "login", json=credentials).status_code == 200
    assert client.cookies[SESSION_COOKIE] != token


@pytest.mark.parametrize("action", ["register", "login", "logout"])
def test_auth_mutations_require_matching_origin_and_csrf(client, account, action):
    raw = browser_headers(client)
    bodies = {
        "register": account,
        "login": {"email": account["email"], "password": account["password"]},
    }
    path = f"{AUTH}/{action}"
    for headers, error in (
        ({CSRF_HEADER: raw[CSRF_HEADER]}, "invalid_origin"),
        (raw | {"Origin": "https://other.example.test"}, "invalid_origin"),
        ({"Origin": ORIGIN}, "invalid_csrf"),
        (raw | {CSRF_HEADER: "0" * 64}, "invalid_csrf"),
    ):
        response = client.post(path, json=bodies.get(action), headers=headers)
        assert response.status_code == 403
        assert response.json()["code"] == error
        assert "access-control-allow-origin" not in response.headers


def test_logout_clears_cookie_and_revokes_session(client, account, engine):
    pre_auth = browser_headers(client)
    assert CSRF_SEED_COOKIE in client.cookies
    assert client.post(f"{AUTH}/register", json=account, headers=pre_auth).status_code == 201
    token = client.cookies[SESSION_COOKIE]
    assert CSRF_SEED_COOKIE not in client.cookies

    stale = client.post(f"{AUTH}/logout", headers=pre_auth)
    assert stale.status_code == 403
    assert client.get(f"{AUTH}/me").status_code == 200
    headers = browser_headers(client)
    foreign = client.post(f"{AUTH}/logout", headers=headers | {"Origin": "https://evil.test"})
    assert foreign.status_code == 403
    response = client.post(f"{AUTH}/logout", headers=headers)
    assert response.status_code == 204
    assert not response.content
    session_cookie = next(
        cookie for cookie in response.headers.get_list("set-cookie")
        if cookie.startswith(SESSION_COOKIE + "=")
    )
    assert "Max-Age=0" in session_cookie
    assert SESSION_COOKIE not in client.cookies
    assert client.get(f"{AUTH}/me").status_code == 401
    replay = client.get(f"{AUTH}/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"})
    assert replay.status_code == 401
    with Session(engine) as db:
        login = db.scalar(select(UserSession).where(UserSession.token_hash == digest(token)))
        assert login.revoked_at is not None


def test_auth_rate_limit_is_bounded_and_reports_retry_window(auth_settings):
    settings = auth_settings.model_copy(
        update={"auth_rate_limit": 2, "auth_rate_window_seconds": 60}
    )
    with TestClient(
        create_app(settings), base_url=ORIGIN, client=("198.51.100.67", 58300)
    ) as browser:
        headers = browser_headers(browser)
        body = {"email": "missing@example.test", "password": "synthetic incorrect password"}
        assert browser.post(f"{AUTH}/login", json=body, headers=headers).status_code == 401
        assert browser.post(f"{AUTH}/login", json=body, headers=headers).status_code == 401
        response = browser.post(f"{AUTH}/login", json=body, headers=headers)
        assert response.status_code == 429
        assert response.json()["code"] == "rate_limited"
        assert 1 <= int(response.headers["retry-after"]) <= 60
