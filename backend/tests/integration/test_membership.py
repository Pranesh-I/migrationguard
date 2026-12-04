from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.security import SESSION_COOKIE
from app.db.models import AuditEvent, Invitation, Membership, User
from tests.integration.browser import AUTH, browser_headers, digest, post, use_session

pytestmark = pytest.mark.integration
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


def patch_role(client, actor, org, user_id, role):
    use_session(client, actor["token"])
    return client.patch(
        f"/api/v1/orgs/{org}/members/{user_id}", json={"role": role},
        headers=browser_headers(client),
    )


def audit_actions(engine, org_slug):
    with Session(engine) as db:
        return db.execute(text(
            "SELECT a.action, a.details FROM audit_events a "
            "JOIN organizations o ON o.id = a.org_id WHERE o.slug = :slug ORDER BY a.created_at"
        ), {"slug": org_slug}).all()


def test_invitation_is_hashed_and_new_user_joins_with_the_invited_role(client, engine):
    admin = register(client)
    email = f"new-{uuid4().hex}@Example.TEST"
    created = invite(client, admin, email, "developer")

    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    issued = created.json()
    assert issued["email"] == email.lower()
    assert issued["role"] == "developer"
    with Session(engine) as db:
        stored = db.get(Invitation, issued["id"])
        assert stored.token_hash == digest(issued["token"])
        assert issued["token"] not in stored.token_hash
        assert stored.expires_at > datetime.now(UTC) + timedelta(days=6)

    joined = accept(client, issued["token"], password=PASSWORD)
    assert joined.status_code == 200
    assert joined.json()["memberships"] == [
        {"org_id": joined.json()["memberships"][0]["org_id"], "org_slug": admin["org"],
         "role": "developer"}
    ]
    assert client.get(f"{AUTH}/me").json()["email"] == email.lower()
    assert [action for action, _ in audit_actions(engine, admin["org"])] == [
        "invitation.created", "invitation.accepted",
    ]
    for _, details in audit_actions(engine, admin["org"]):
        assert issued["token"] not in str(details)


def test_valid_invitation_works_exactly_once(client):
    admin = register(client)
    token = invite(client, admin, f"once-{uuid4().hex}@example.test", "viewer").json()["token"]

    assert accept(client, token, password=PASSWORD).status_code == 200
    for session in (client.cookies[SESSION_COOKIE], None):
        replay = accept(client, token, session=session, password=PASSWORD)
        assert replay.status_code == 404
        assert replay.json()["code"] == "invalid_invitation"


def test_expired_and_unknown_invitations_fail_without_side_effects(client, engine):
    admin = register(client)
    email = f"late-{uuid4().hex}@example.test"
    issued = invite(client, admin, email, "viewer").json()
    with Session(engine) as db, db.begin():
        db.execute(update(Invitation).where(Invitation.id == issued["id"])
                   .values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))

    for token in (issued["token"], "x" * 43, "short"):
        response = accept(client, token, password=PASSWORD)
        assert response.status_code == 404
        assert response.json()["code"] == "invalid_invitation"
        assert SESSION_COOKIE not in client.cookies
    with Session(engine) as db:
        assert db.scalar(select(User).where(User.normalized_email == email)) is None
        assert db.get(Invitation, issued["id"]).accepted_at is None


def test_existing_accounts_must_sign_in_as_the_invited_email(client, engine):
    admin = register(client)
    invitee = register(client, "invitee")
    stranger = register(client, "stranger")
    issued = invite(client, admin, invitee["email"], "developer").json()

    signed_out = accept(client, issued["token"], password=PASSWORD)
    assert signed_out.status_code == 401
    assert signed_out.json()["code"] == "login_required"
    wrong_user = accept(client, issued["token"], session=stranger["token"])
    assert wrong_user.status_code == 403
    assert wrong_user.json()["code"] == "invitation_mismatch"
    with Session(engine) as db:
        # Rejected attempts roll back, so the invite is still usable by its owner.
        assert db.get(Invitation, issued["id"]).accepted_at is None

    accepted = accept(client, issued["token"], session=invitee["token"])
    assert accepted.status_code == 200
    assert {m["org_slug"]: m["role"] for m in accepted.json()["memberships"]} == {
        invitee["org"]: "admin", admin["org"]: "developer",
    }
    again = invite(client, admin, invitee["email"], "viewer")
    assert again.status_code == 409
    assert again.json()["code"] == "already_member"


def test_last_admin_cannot_be_demoted_and_role_changes_are_audited(client, engine):
    admin = register(client)
    sole = patch_role(client, admin, admin["org"], admin["id"], "viewer")
    assert sole.status_code == 409
    assert sole.json()["code"] == "last_admin"

    second = join(client, admin, "developer")
    assert patch_role(client, admin, admin["org"], second["id"], "admin").json()["role"] == "admin"
    demoted = patch_role(client, second, admin["org"], admin["id"], "viewer")
    assert demoted.status_code == 200
    assert demoted.json() == {"user_id": admin["id"], "email": admin["email"], "role": "viewer"}
    last = patch_role(client, second, admin["org"], second["id"], "developer")
    assert last.status_code == 409
    # Setting the current role is a no-op and is not audited.
    assert patch_role(client, second, admin["org"], second["id"], "admin").status_code == 200

    changes = [details for action, details in audit_actions(engine, admin["org"])
               if action == "membership.role_changed"]
    assert changes == [{"from": "developer", "to": "admin"}, {"from": "admin", "to": "viewer"}]
    with Session(engine) as db:
        admins = db.scalar(select(func.count()).select_from(Membership).join(User).where(
            User.normalized_email.in_([admin["email"], second["email"]]),
            Membership.role == "admin",
        ))
        assert admins == 1


def test_role_policy_and_tenant_boundaries(client):
    admin = register(client)
    developer = join(client, admin, "developer")
    viewer = join(client, admin, "viewer")
    outsider = register(client, "outsider")
    org = admin["org"]
    members_url = f"/api/v1/orgs/{org}/members"

    for member in (admin, developer, viewer):
        use_session(client, member["token"])
        assert client.get(members_url).status_code == 200
    use_session(client, viewer["token"])
    assert {m["role"] for m in client.get(members_url).json()} == {"admin", "developer", "viewer"}

    for member in (developer, viewer):
        use_session(client, member["token"])
        denied_invite = client.post(
            f"/api/v1/orgs/{org}/invitations",
            json={"email": f"x-{uuid4().hex}@example.test", "role": "viewer"},
            headers=browser_headers(client),
        )
        denied_patch = patch_role(client, member, org, member["id"], "admin")
        assert denied_invite.status_code == 403
        assert denied_invite.json()["code"] == "forbidden"
        assert denied_patch.status_code == 403

    # Outsiders cannot tell a foreign organization from a missing one.
    use_session(client, outsider["token"])
    for url in (members_url, "/api/v1/orgs/no-such-org/members"):
        response = client.get(url)
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
    assert patch_role(client, outsider, org, admin["id"], "viewer").status_code == 404
    # Admins cannot reach users outside their own organization through their org.
    assert patch_role(client, admin, org, outsider["id"], "viewer").status_code == 404
    assert patch_role(client, admin, org, uuid4(), "viewer").status_code == 404

    use_session(client, None)
    assert client.get(members_url).status_code == 401


def test_membership_mutations_require_csrf_and_valid_roles(client):
    admin = register(client)
    use_session(client, admin["token"])
    url = f"/api/v1/orgs/{admin['org']}/invitations"
    body = {"email": f"x-{uuid4().hex}@example.test", "role": "viewer"}

    assert client.post(url, json=body).status_code == 403
    headers = browser_headers(client)
    assert client.post(url, json=body | {"role": "owner"}, headers=headers).status_code == 422
    assert client.post(url, json=body | {"email": "nope"}, headers=headers).status_code == 422


def test_audit_events_are_append_only(client, engine):
    admin = register(client)
    event_id = invite(client, admin, f"x-{uuid4().hex}@example.test", "viewer").json()["id"]
    with Session(engine) as db:
        event_id = db.scalar(select(AuditEvent.id).where(AuditEvent.target_id == event_id))
        assert event_id is not None
    with Session(engine) as db, pytest.raises(DBAPIError) as error:
        db.execute(update(AuditEvent).where(AuditEvent.id == event_id).values(action="edited"))
    assert "append-only" in str(error.value)
