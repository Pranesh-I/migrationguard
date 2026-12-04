from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import DB, PresentedSession, optional_account
from app.api.errors import error_response, error_responses
from app.api.schemas.auth import (
    AcceptInvitationRequest,
    AccountResponse,
    CsrfResponse,
    LoginRequest,
    MembershipResponse,
    RegisterRequest,
)
from app.core.errors import ApiError
from app.core.security import (
    clear_auth_cookies,
    issue_csrf_token,
    limit_auth,
    require_browser_mutation,
    set_session_cookie,
)
from app.core.settings import Settings
from app.db.models import User
from app.domain import audit, auth, membership
from app.domain.policy import Role

router = APIRouter(prefix="/auth", tags=["auth"])


def _account(user: User) -> AccountResponse:
    return AccountResponse(
        id=user.id,
        email=user.normalized_email,
        memberships=[
            MembershipResponse(
                org_id=membership.org_id,
                org_slug=membership.organization.slug,
                role=Role(membership.role),
            )
            for membership in sorted(user.memberships, key=lambda item: item.organization.slug)
        ],
    )


@router.get("/csrf", dependencies=[Depends(limit_auth)], responses=error_responses(429, 503))
def csrf(request: Request, response: Response) -> CsrfResponse:
    return CsrfResponse(csrf_token=issue_csrf_token(request, response))


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(403, 409, 422, 429, 503),
    dependencies=[Depends(require_browser_mutation), Depends(limit_auth)],
)
def register(
    body: RegisterRequest, request: Request, response: Response, db: DB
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


@router.post(
    "/login",
    response_model=AccountResponse,
    dependencies=[Depends(require_browser_mutation), Depends(limit_auth)],
    responses=error_responses(401, 403, 422, 429, 503),
)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: DB,
    session_token: PresentedSession = None,
) -> AccountResponse | Response:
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
        # Return the same generic error while committing the anonymous failure event.
        audit.record(db, action=audit.Action.LOGIN_FAILED, target=audit.Target.AUTHENTICATION,
                     target_id=None)
        return error_response(request, 401, "invalid_credentials", "Invalid email or password")
    set_session_cookie(response, token, settings)
    return _account(user)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 422),
    dependencies=[Depends(require_browser_mutation)],
)
def logout(
    request: Request, response: Response, db: DB, session_token: PresentedSession = None
) -> None:
    actor_id = auth.revoke_session(db, session_token, now=datetime.now(UTC))
    if actor_id is None:
        raise ApiError(401, "invalid_session", "Invalid or expired session")
    audit.record(db, action=audit.Action.LOGOUT, target=audit.Target.USER,
                 target_id=actor_id, actor_id=actor_id)
    clear_auth_cookies(response, request.app.state.settings)


@router.get("/me", responses=error_responses(401, 422))
def me(response: Response, db: DB, session_token: PresentedSession = None) -> AccountResponse:
    user = auth.current_user(db, session_token)
    if user is None:
        raise ApiError(401, "invalid_session", "Invalid or expired session")
    response.headers["Cache-Control"] = "no-store"
    return _account(user)


@router.post(
    "/invitations/accept",
    responses=error_responses(401, 403, 404, 409, 422, 429, 503),
    dependencies=[Depends(require_browser_mutation), Depends(limit_auth)],
)
def accept_invitation(
    body: AcceptInvitationRequest,
    request: Request,
    response: Response,
    db: DB,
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
