"""Helpers that drive the API like the same-origin browser client."""

from hashlib import sha256

from app.core.security import CSRF_HEADER, SESSION_COOKIE

AUTH = "/api/v1/auth"
ORIGIN = "https://migrationguard.example.test"


def digest(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def browser_headers(client):
    response = client.get(f"{AUTH}/csrf")
    assert response.status_code == 200
    return {"Origin": ORIGIN, CSRF_HEADER: response.json()["csrf_token"]}


def post(client, action, *, json=None):
    return client.post(f"{AUTH}/{action}", json=json, headers=browser_headers(client))


def use_session(client, token: str | None) -> None:
    """Switch the shared client to another signed-in user (or to signed out)."""
    client.cookies.clear()
    if token is not None:
        client.cookies.set(SESSION_COOKIE, token)
