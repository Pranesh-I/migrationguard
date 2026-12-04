"""Request dependencies that resolve the caller and their organization role."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Cookie, Depends, Path
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas.common import Slug
from app.core.errors import ApiError
from app.core.security import SESSION_COOKIE
from app.db.models import Membership, Organization, User
from app.db.session import request_session
from app.domain import auth
from app.domain.policy import Permission, allows

DB = Annotated[Session, Depends(request_session, scope="function")]
PresentedSession = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


def optional_account(db: DB, session_token: PresentedSession = None) -> User | None:
    return auth.current_user(db, session_token)


def current_account(user: Annotated[User | None, Depends(optional_account)]) -> User:
    if user is None:
        raise ApiError(401, "invalid_session", "Invalid or expired session")
    return user


CurrentUser = Annotated[User, Depends(current_account)]


@dataclass(frozen=True)
class OrgAccess:
    org: Organization
    user: User
    role: str


def org_access(
    db: DB, user: CurrentUser, org: Annotated[Slug, Path()]
) -> OrgAccess:
    row = db.execute(
        select(Organization, Membership.role)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Organization.slug == org, Membership.user_id == user.id)
    ).first()
    # Non-members cannot tell a foreign organization from a missing one.
    if row is None:
        raise ApiError(404, "not_found", "Organization not found")
    return OrgAccess(org=row[0], user=user, role=row[1])


def require(permission: Permission) -> Callable[..., OrgAccess]:
    def check(access: Annotated[OrgAccess, Depends(org_access)]) -> OrgAccess:
        if not allows(access.role, permission):
            raise ApiError(403, "forbidden", "Your role does not allow this action")
        return access

    return check
