from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.audit_retention import main as run_retention
from app.core.security import SESSION_COOKIE
from app.db.models import AuditEvent
from app.domain import audit
from tests.integration.browser import browser_headers, digest, invite, post, register

pytestmark = pytest.mark.integration


def test_auth_and_inventory_audit_rows_correlate_with_requests(client, engine, caplog):
    suffix = uuid4().hex
    credentials = {
        "email": f"audit-{suffix}@example.test",
        "password": "synthetic audit password",
    }
    org = f"audit-{suffix}"
    registered = post(client, "register", json=credentials | {"org_slug": org})
    assert registered.status_code == 201
    user = UUID(registered.json()["id"])
    organization = UUID(registered.json()["memberships"][0]["org_id"])
    original_token = client.cookies[SESSION_COOKIE]

    failed = post(client, "login", json=credentials | {"password": "synthetic wrong password"})
    assert failed.status_code == 401
    assert "set-cookie" not in failed.headers
    assert client.cookies[SESSION_COOKIE] == original_token
    logged_in = post(client, "login", json=credentials)
    assert logged_in.status_code == 200
    session_token = client.cookies[SESSION_COOKIE]
    invitation = invite(client, {"org": org, "token": session_token},
                        f"invitation-{suffix}@example.test", "viewer")
    assert invitation.status_code == 201
    project = client.post(f"/api/v1/orgs/{org}/projects", json={"slug": "shopsphere"},
                          headers=browser_headers(client))
    assert project.status_code == 201
    url = f"/api/v1/projects/{project.json()['id']}/services"
    service = client.post(url, json={"slug": "payment"}, headers=browser_headers(client))
    assert service.status_code == 201
    synthetic_dsn = "postgresql://fake:synthetic-secret@example.test/platform"
    changed = client.patch(f"{url}/{service.json()['id']}", json={"repository_url": synthetic_dsn},
                           headers=browser_headers(client))
    assert changed.status_code == 200
    logged_out = post(client, "logout")
    assert logged_out.status_code == 204

    requests = {
        audit.Action.REGISTERED: registered,
        audit.Action.LOGIN_FAILED: failed,
        audit.Action.LOGIN: logged_in,
        audit.Action.INVITATION_CREATED: invitation,
        audit.Action.PROJECT_CREATED: project,
        audit.Action.SERVICE_CREATED: service,
        audit.Action.SERVICE_UPDATED: changed,
        audit.Action.LOGOUT: logged_out,
    }
    request_ids = {UUID(response.headers["X-Request-ID"]) for response in requests.values()}
    with Session(engine) as db:
        events = list(db.scalars(select(AuditEvent).where(AuditEvent.request_id.in_(request_ids))))
    assert len(events) == len(requests)
    by_action = {event.action: event for event in events}
    for action, response in requests.items():
        event = by_action[action]
        assert event.request_id == UUID(response.headers["X-Request-ID"])
        assert event.actor_user_id == (None if action == audit.Action.LOGIN_FAILED else user)
        assert event.created_at.utcoffset() == timedelta(0)
    assert by_action[audit.Action.LOGIN_FAILED].details == {}
    assert by_action[audit.Action.LOGIN_FAILED].org_id is None
    assert by_action[audit.Action.LOGIN].target_id == str(user)
    assert by_action[audit.Action.PROJECT_CREATED].org_id == organization
    assert by_action[audit.Action.INVITATION_CREATED].target_id == invitation.json()["id"]
    assert by_action[audit.Action.SERVICE_UPDATED].details == {"fields": ["repository_url"]}

    output = caplog.text + repr([
        (event.action, event.target_type, event.target_id, event.details) for event in events
    ])
    for secret in (
        credentials["password"], credentials["email"], "synthetic wrong password", original_token,
        session_token, digest(session_token), invitation.json()["token"], synthetic_dsn,
    ):
        assert secret not in output


def test_audit_allowlist_and_future_lifecycle_events(client, engine):
    admin = register(client)
    org = UUID(client.get("/api/v1/auth/me").json()["memberships"][0]["org_id"])
    actor = UUID(admin["id"])
    environment, snapshot, previous, token_id = [uuid4() for _ in range(4)]
    contaminated = {
        "fields": ["slug", "raw-cookie", {"password": "raw-password"}],
        "role": "postgresql://fake:secret@example.test/db",
        "password": "raw-password",
        "sql": "SELECT sample_data",
        "snapshot_id": "raw-token",
    }
    with Session(engine) as db, db.begin():
        audit.record(db, action=audit.Action.ENVIRONMENT_UPDATED, target=audit.Target.ENVIRONMENT,
                     target_id=environment, actor_id=actor, org_id=org, details=contaminated)
        audit.record_baseline_selection(db, org_id=org, actor_id=actor, environment_id=environment,
                                        snapshot_id=snapshot, previous_snapshot_id=previous)
        for action in (audit.Action.TOKEN_ISSUED, audit.Action.TOKEN_ROTATED,
                       audit.Action.TOKEN_REVOKED):
            audit.record_service_token_change(db, org_id=org, actor_id=actor, token_id=token_id,
                                              action=action)
    with Session(engine) as db:
        events = {row.action: row for row in db.scalars(select(AuditEvent).where(
            AuditEvent.org_id == org, AuditEvent.target_id.in_([str(environment), str(token_id)]),
        ))}
    assert events[audit.Action.ENVIRONMENT_UPDATED].details == {"fields": ["slug"]}
    assert events[audit.Action.BASELINE_SELECTED].details == {
        "snapshot_id": str(snapshot), "previous_snapshot_id": str(previous),
    }
    assert len(events) == 5
    assert all(event.actor_user_id == actor for event in events.values())
    assert all(event.request_id is None for event in events.values())
    assert all(event.details == {} for event in events.values() if event.target_id == str(token_id))


def test_retention_preview_and_bounded_cleanup_are_reserved_for_owner(
    platform_database, engine, monkeypatch, capsys,
):
    oldest, expired, recent = [uuid4() for _ in range(3)]
    now = datetime.now(UTC)
    with Session(engine) as db, db.begin():
        for event_id, age in ((oldest, 182), (expired, 181), (recent, 179)):
            db.add(AuditEvent(id=event_id, action=audit.Action.LOGIN_FAILED,
                              target_type=audit.Target.AUTHENTICATION, target_id="unknown",
                              created_at=now - timedelta(days=age)))

    with Session(engine) as db, pytest.raises(DBAPIError, match="table owner role"):
        db.execute(delete(AuditEvent).where(AuditEvent.id == oldest))

    def remaining():
        with Session(engine) as db:
            return set(db.scalars(select(AuditEvent.id).where(
                AuditEvent.id.in_((oldest, expired, recent)),
            )))

    monkeypatch.setenv("MIGRATION_DATABASE_URL", platform_database.migration.render_as_string(
        hide_password=False,
    ))
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", "180")
    monkeypatch.setenv("AUDIT_RETENTION_BATCH_SIZE", "1")
    assert run_retention([]) == 0
    assert "eligible_in_batch=1" in capsys.readouterr().out
    assert remaining() == {oldest, expired, recent}
    assert run_retention(["--apply"]) == 0
    assert "deleted=1" in capsys.readouterr().out
    assert remaining() == {expired, recent}
    assert run_retention(["--apply"]) == 0
    assert remaining() == {recent}
