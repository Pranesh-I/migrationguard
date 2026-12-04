"""Invitations, acceptance and role changes for one organization.

Every function runs inside the caller's transaction, so a raised error rolls
back the invitation consumption, membership row and audit event together.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.models import AuditEvent, Invitation, Membership, Organization, User
from app.domain import auth
from app.domain.policy import Role


@dataclass(frozen=True)
class IssuedInvitation:
    invitation: Invitation
    token: str


def audit(
    db: Session,
    *,
    org_id: UUID | None,
    actor_id: UUID | None,
    action: str,
    target_type: str,
    target_id: UUID | str,
    details: dict[str, Any] | None = None,
) -> None:
    """Record an access-sensitive change. Never pass secrets in details."""
    db.add(AuditEvent(
        org_id=org_id,
        actor_user_id=actor_id,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        details=details or {},
    ))


def _is_member(db: Session, org_id: UUID, email: str) -> bool:
    return db.scalar(
        select(func.count())
        .select_from(Membership)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == org_id, User.normalized_email == email)
    ) > 0


def create_invitation(
    db: Session, *, org_id: UUID, actor_id: UUID, email: str, role: Role, ttl_seconds: int
) -> IssuedInvitation:
    if _is_member(db, org_id, email):
        raise ApiError(409, "already_member", "That user is already a member")
    token = token_urlsafe(32)
    invitation = Invitation(
        org_id=org_id,
        token_hash=auth.token_digest(token),
        invited_email=email,
        role=role.value,
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
    )
    db.add(invitation)
    db.flush()
    audit(
        db, org_id=org_id, actor_id=actor_id, action="invitation.created",
        target_type="invitation", target_id=invitation.id, details={"role": role.value},
    )
    return IssuedInvitation(invitation, token)


def _claim(db: Session, token: str) -> Invitation:
    """Consume a pending invitation atomically, so concurrent accepts get one winner."""
    digest = auth.token_digest(token)
    now = datetime.now(UTC)
    invitation = None
    if digest is not None:
        invitation = db.scalar(
            update(Invitation)
            .where(
                Invitation.token_hash == digest,
                Invitation.accepted_at.is_(None),
                Invitation.expires_at > now,
            )
            .values(accepted_at=now)
            .returning(Invitation)
        )
    if invitation is None:
        # Unknown, used and expired tokens look the same to the caller.
        raise ApiError(404, "invalid_invitation", "Invitation is invalid or has expired")
    return invitation


def accept_invitation(
    db: Session,
    *,
    token: str,
    current: User | None,
    password: str | None,
    session_ttl_seconds: int,
) -> tuple[User, str | None]:
    """Join the inviting organization. Returns the user and a new session token, if any."""
    invitation = _claim(db, token)
    session_token = None
    if current is not None:
        if current.normalized_email != invitation.invited_email:
            raise ApiError(
                403, "invitation_mismatch", "This invitation is for a different account"
            )
        if db.get(Membership, (invitation.org_id, current.id)) is not None:
            raise ApiError(409, "already_member", "You are already a member")
        user = current
    else:
        user = db.scalar(select(User).where(User.normalized_email == invitation.invited_email))
        if user is not None:
            raise ApiError(401, "login_required", "Sign in to accept this invitation")
        if password is None:
            raise ApiError(
                422, "password_required", "Choose a password to create your account"
            )
        user = User(
            normalized_email=invitation.invited_email,
            password_hash=auth.hash_password(password),
        )
        db.add(user)
        session_token = auth.issue_session(db, user, datetime.now(UTC), session_ttl_seconds)

    db.add(Membership(org_id=invitation.org_id, user=user, role=invitation.role))
    db.flush()
    audit(
        db, org_id=invitation.org_id, actor_id=user.id, action="invitation.accepted",
        target_type="invitation", target_id=invitation.id, details={"role": invitation.role},
    )
    db.expire(user, ["memberships"])
    return user, session_token


def list_members(db: Session, org_id: UUID) -> list[tuple[User, Membership]]:
    return list(db.execute(
        select(User, Membership)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.org_id == org_id)
        .order_by(User.normalized_email)
    ).all())


def change_role(
    db: Session, *, org_id: UUID, actor_id: UUID, user_id: UUID, role: Role
) -> Membership:
    # Serialize role changes per organization so two admins cannot demote each other at once.
    db.execute(select(Organization.id).where(Organization.id == org_id).with_for_update())
    membership = db.get(Membership, (org_id, user_id), populate_existing=True)
    if membership is None:
        raise ApiError(404, "not_found", "Member not found")
    previous = membership.role
    if previous == role.value:
        return membership
    if previous == Role.ADMIN:
        admins = db.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.org_id == org_id, Membership.role == Role.ADMIN.value)
        )
        if admins <= 1:
            raise ApiError(
                409, "last_admin", "An organization must keep at least one admin"
            )
    membership.role = role.value
    audit(
        db, org_id=org_id, actor_id=actor_id, action="membership.role_changed",
        target_type="user", target_id=user_id, details={"from": previous, "to": role.value},
    )
    db.flush()
    return membership
