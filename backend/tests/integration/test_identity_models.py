from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Invitation, Membership, Organization, User, UserSession

pytestmark = pytest.mark.integration


@pytest.fixture
def identity_session(platform_database):
    engine = create_engine(platform_database.migration, hide_parameters=True)
    try:
        with Session(engine) as session:
            session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
            yield session
    finally:
        engine.dispose()


def reject(session, row, constraint):
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.add(row)
        session.flush()
    assert error.value.orig.diag.constraint_name == constraint


def test_identity_relationships_and_timestamps(identity_session):
    session = identity_session
    user = User(normalized_email="engineer@example.test", password_hash="test-password-hash")
    north = Organization(slug="north-team")
    south = Organization(slug="south-team")
    session.add_all([user, north, south])
    session.flush()
    expiry = datetime(2030, 1, 1, 12, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    session.add_all([
        Membership(user_id=user.id, org_id=north.id, role="admin"),
        Membership(user_id=user.id, org_id=south.id, role="viewer"),
        Invitation(
            org_id=north.id, invited_email="new@example.test", role="developer",
            token_hash="a" * 64, expires_at=expiry,
        ),
        UserSession(user_id=user.id, token_hash="b" * 64, expires_at=expiry),
        UserSession(user_id=user.id, token_hash="c" * 64, expires_at=expiry),
    ])
    session.flush()
    session.expire_all()

    assert isinstance(user.id, UUID) and isinstance(north.id, UUID)
    assert user.created_at.utcoffset() == timedelta(0)
    assert {membership.organization.slug: membership.role for membership in user.memberships} == {
        "north-team": "admin",
        "south-team": "viewer",
    }
    assert north.memberships[0].user is user
    invitation, = north.invitations
    assert invitation.invited_email == "new@example.test"
    assert invitation.accepted_at is None
    assert invitation.expires_at == expiry.astimezone(UTC)
    assert invitation.expires_at.utcoffset() == timedelta(0)
    assert len(user.sessions) == 2
    assert all(login.revoked_at is None and login.user is user for login in user.sessions)


def test_email_and_slug_constraints(identity_session):
    session = identity_session
    session.add_all([
        User(normalized_email="engineer@example.test", password_hash="test-hash"),
        Organization(slug="example"),
    ])
    session.flush()

    reject(
        session, User(normalized_email="engineer@example.test", password_hash="another-test-hash"),
        "uq_users_normalized_email",
    )
    reject(
        session, User(normalized_email=" Engineer@example.test ", password_hash="test-hash"),
        "ck_users_normalized_email",
    )
    reject(session, Organization(slug="example"), "uq_organizations_slug")
    reject(session, Organization(slug="Example"), "ck_organizations_slug")


def test_membership_pair_roles_and_foreign_keys(identity_session):
    session = identity_session
    user = User(normalized_email="member@example.test", password_hash="test-hash")
    organization = Organization(slug="example")
    session.add_all([user, organization])
    session.flush()
    session.add(Membership(user_id=user.id, org_id=organization.id, role="admin"))
    session.flush()
    reject(
        session, Membership(user_id=user.id, org_id=organization.id, role="viewer"),
        "pk_memberships",
    )
    second_org = Organization(slug="second")
    session.add(second_org)
    session.flush()
    reject(
        session, Membership(user_id=user.id, org_id=second_org.id, role="owner"),
        "ck_memberships_role",
    )
    reject(
        session, Membership(user_id=user.id, org_id=uuid4(), role="viewer"),
        "fk_memberships_org_id_organizations",
    )
    reject(
        session, Membership(user_id=uuid4(), org_id=organization.id, role="viewer"),
        "fk_memberships_user_id_users",
    )


def test_invitation_and_session_constraints(identity_session):
    session = identity_session
    user = User(normalized_email="member@example.test", password_hash="test-hash")
    organization = Organization(slug="example")
    session.add_all([user, organization])
    session.flush()
    expiry = datetime.now(UTC) + timedelta(hours=1)

    def invitation(**overrides):
        values = {
            "org_id": organization.id, "invited_email": "new@example.test",
            "role": "viewer", "token_hash": "a" * 64, "expires_at": expiry,
        }
        return Invitation(**(values | overrides))

    session.add_all([
        invitation(),
        UserSession(user_id=user.id, token_hash="b" * 64, expires_at=expiry),
    ])
    session.flush()
    reject(session, invitation(), "uq_invitations_token_hash")
    reject(session, invitation(token_hash="c" * 64, role="owner"), "ck_invitations_role")
    reject(
        session, invitation(token_hash="d" * 64, org_id=uuid4()),
        "fk_invitations_org_id_organizations",
    )
    reject(
        session, UserSession(user_id=user.id, token_hash="b" * 64, expires_at=expiry),
        "uq_sessions_token_hash",
    )
    reject(
        session, UserSession(user_id=uuid4(), token_hash="e" * 64, expires_at=expiry),
        "fk_sessions_user_id_users",
    )
