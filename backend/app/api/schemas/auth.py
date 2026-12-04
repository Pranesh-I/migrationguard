from uuid import UUID

from pydantic import Field, SecretStr

from app.api.schemas.common import Email, Input, Output, Slug
from app.domain.policy import Role


class LoginRequest(Input):
    email: Email
    password: SecretStr = Field(min_length=1, max_length=128)


class RegisterRequest(LoginRequest):
    password: SecretStr = Field(min_length=12, max_length=128)
    org_slug: Slug


class AcceptInvitationRequest(Input):
    token: SecretStr = Field(min_length=1, max_length=64)
    # Only needed when the invitee has no account yet.
    password: SecretStr | None = Field(default=None, min_length=12, max_length=128)


class MembershipResponse(Output):
    org_id: UUID
    org_slug: Slug
    role: Role


class AccountResponse(Output):
    id: UUID
    email: Email
    memberships: list[MembershipResponse]


class CsrfResponse(Output):
    csrf_token: str
