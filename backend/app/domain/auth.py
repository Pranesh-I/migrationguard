from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import valid_token
from app.db.models import Membership, Organization, User, UserSession
from app.domain import audit

_passwords = PasswordHasher(type=Type.ID)
_dummy_hash = _passwords.hash(token_urlsafe(32))


class RegistrationConflict(Exception):
    pass


class InvalidCredentials(Exception):
    pass


def token_digest(token: str | None) -> str | None:
    if not valid_token(token):
        return None
    return sha256(token.encode("ascii")).hexdigest()


def hash_password(password: str) -> str:
    return _passwords.hash(password)


def issue_session(db: Session, user: User, now: datetime, ttl_seconds: int) -> str:
    token = token_urlsafe(32)
    db.add(UserSession(
        user=user,
        token_hash=sha256(token.encode("ascii")).hexdigest(),
        expires_at=now + timedelta(seconds=ttl_seconds),
    ))
    return token


def register(
    db: Session, *, email: str, password: str, org_slug: str, ttl_seconds: int
) -> tuple[User, str]:
    user = User(normalized_email=email, password_hash=hash_password(password))
    user.memberships.append(Membership(organization=Organization(slug=org_slug), role="admin"))
    db.add(user)
    token = issue_session(db, user, datetime.now(UTC), ttl_seconds)
    try:
        db.flush()
    except IntegrityError as error:
        constraint = error.orig.diag.constraint_name
        if constraint in {"uq_users_normalized_email", "uq_organizations_slug"}:
            raise RegistrationConflict from None
        raise
    audit.record(
        db, action=audit.Action.REGISTERED, target=audit.Target.USER, target_id=user.id,
        org_id=user.memberships[0].org_id, actor_id=user.id,
    )
    return user, token


def login(
    db: Session, *, email: str, password: str, previous_token: str | None, ttl_seconds: int
) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.normalized_email == email))
    try:
        _passwords.verify(user.password_hash if user else _dummy_hash, password)
    except (VerificationError, InvalidHashError):
        raise InvalidCredentials from None
    if user is None:
        raise InvalidCredentials

    now = datetime.now(UTC)
    revoke_session(db, previous_token, now=now)
    # Sign-in is account-level. The account can have multiple organizations.
    audit.record(db, action=audit.Action.LOGIN, target=audit.Target.USER,
                 target_id=user.id, actor_id=user.id)
    return user, issue_session(db, user, now, ttl_seconds)


def revoke_session(db: Session, token: str | None, *, now: datetime) -> UUID | None:
    digest = token_digest(token)
    if digest is None:
        return None
    return db.scalar(
        update(UserSession)
        .where(
            UserSession.token_hash == digest,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .values(revoked_at=now)
        .returning(UserSession.user_id)
    )


def current_user(db: Session, token: str | None) -> User | None:
    digest = token_digest(token)
    if digest is None:
        return None
    return db.scalar(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.token_hash == digest,
            UserSession.expires_at > datetime.now(UTC),
            UserSession.revoked_at.is_(None),
        )
    )
