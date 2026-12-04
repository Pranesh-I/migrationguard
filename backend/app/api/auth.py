from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.orm import Session

from app.api.deps import optional_account
from app.core.errors import ApiError
from app.core.security import (
    SESSION_COOKIE,
    clear_auth_cookies,
    issue_csrf_token,
    limit_auth,
    require_browser_mutation,
    set_session_cookie,
)
from app.core.settings import Settings
from app.db.models import User
from app.db.session import request_session
from app.domain import auth, membership

router = APIRouter(prefix="/auth", tags=["auth"])
AuthDB = Annotated[Session, Depends(request_session, scope="function")]
PresentedSession = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    email: str = Field(
        max_length=320,
        pattern=r"^[a-z0-9.!#$%&'*+/=?^_{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$",
    )
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class RegisterRequest(LoginRequest):
    password: SecretStr = Field(min_length=12, max_length=128)
    org_slug: str = Field(max_length=63, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")


class AcceptInvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    token: SecretStr = Field(min_length=1, max_length=64)
    # Only needed when the invitee has no account yet.
    password: SecretStr | None = Field(default=None, min_length=12, max_length=128)


class MembershipResponse(BaseModel):
    org_id: UUID
    org_slug: str
    role: str


class AccountResponse(BaseModel):
    id: UUID
    email: str
    memberships: list[MembershipResponse]


class CsrfResponse(BaseModel):
    csrf_token: str



def _account(user: User) -> AccountResponse:
    return AccountResponse(
        id=user.id,
        email=user.normalized_email,
        memberships=[
            MembershipResponse(
                org_id=membership.org_id,
                org_slug=membership.organization.slug,
                role=membership.role,
            )
            for membership in sorted(user.memberships, key=lambda item: item.organization.slug)
        ],
    )


@router.get("/csrf", dependencies=[Depends(limit_auth)])
def csrf(request: Request, response: Response) -> CsrfResponse:
    return CsrfResponse(csrf_token=issue_csrf_token(request, response))


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_browser_mutation), Depends(limit_auth)],
)
def register(
    body: RegisterRequest, request: Request, response: Response, db: AuthDB
) -> AccountResponse:
    settings: Settings = request.app.state.settings
    try:
        user, token = auth.register(
            db,
            email=body.email,
            password=body.password.get_secret_value(),
            org_slug=body.org_slug,
            ttl_seconds=settings.session_ttl_seconds,
        )
    except auth.RegistrationConflict:
        raise ApiError(
            409, "registration_conflict", "Email or organization is already in use"
        ) from None
    set_session_cookie(response, token, settings)
    return _account(user)


@router.post("/login", dependencies=[Depends(require_browser_mutation), Depends(limit_auth)])
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AuthDB,
    session_token: PresentedSession = None,
) -> AccountResponse:
    settings: Settings = request.app.state.settings
    try:
        user, token = auth.login(
            db,
            email=body.email,
            password=body.password.get_secret_value(),
            previous_token=session_token,
            ttl_seconds=settings.session_ttl_seconds,
        )
    except auth.InvalidCredentials:
        raise ApiError(401, "invalid_credentials", "Invalid email or password") from None
    set_session_cookie(response, token, settings)
    return _account(user)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_browser_mutation)],
)
def logout(
    request: Request, response: Response, db: AuthDB, session_token: PresentedSession = None
) -> None:
    if not auth.revoke_session(db, session_token, now=datetime.now(UTC)):
        raise ApiError(401, "invalid_session", "Invalid or expired session")
    clear_auth_cookies(response, request.app.state.settings)


@router.get("/me")
def me(response: Response, db: AuthDB, session_token: PresentedSession = None) -> AccountResponse:
    user = auth.current_user(db, session_token)
    if user is None:
        raise ApiError(401, "invalid_session", "Invalid or expired session")
    response.headers["Cache-Control"] = "no-store"
    return _account(user)


@router.post(
    "/invitations/accept",
    dependencies=[Depends(require_browser_mutation), Depends(limit_auth)],
)
def accept_invitation(
    body: AcceptInvitationRequest,
    request: Request,
    response: Response,
    db: AuthDB,
    current: Annotated[User | None, Depends(optional_account)],
) -> AccountResponse:
    settings: Settings = request.app.state.settings
    user, token = membership.accept_invitation(
        db,
        token=body.token.get_secret_value(),
        current=current,
        password=body.password.get_secret_value() if body.password else None,
        session_ttl_seconds=settings.session_ttl_seconds,
    )
    if token is not None:
        set_session_cookie(response, token, settings)
    response.headers["Cache-Control"] = "no-store"
    return _account(user)
