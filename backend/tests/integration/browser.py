"""Helpers that drive the API like the same-origin browser client."""

from hashlib import sha256
from uuid import uuid4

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


PASSWORD = "synthetic test passphrase"


def register(client, label="owner"):
    suffix = uuid4().hex
    body = {"email": f"{label}-{suffix}@example.test", "password": PASSWORD,
            "org_slug": f"org-{suffix}"}
    use_session(client, None)
    response = post(client, "register", json=body)
    assert response.status_code == 201
    return {"id": response.json()["id"], "email": body["email"], "org": body["org_slug"],
            "token": client.cookies[SESSION_COOKIE]}


def invite(client, admin, email, role):
    use_session(client, admin["token"])
    return client.post(
        f"/api/v1/orgs/{admin['org']}/invitations",
        json={"email": email, "role": role},
        headers=browser_headers(client),
    )


def accept(client, token, *, session=None, password=None):
    use_session(client, session)
    body = {"token": token} | ({"password": password} if password else {})
    return post(client, "invitations/accept", json=body)


def join(client, admin, role, label="member"):
    """Invite a brand-new user and let them create their account by accepting."""
    email = f"{label}-{uuid4().hex}@example.test"
    token = invite(client, admin, email, role).json()["token"]
    response = accept(client, token, password=PASSWORD)
    assert response.status_code == 200
    return {"id": response.json()["id"], "email": email, "token": client.cookies[SESSION_COOKIE]}
