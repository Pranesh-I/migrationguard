from uuid import UUID

from app.api.schemas.common import BodyRole, Email, Input, Output, UtcTimestamp
from app.domain.policy import Role


class InvitationRequest(Input):
    email: Email
    role: BodyRole


class InvitationResponse(Output):
    id: UUID
    email: Email
    role: Role
    expires_at: UtcTimestamp
    # Shown once to the admin to share with the invitee; only its hash is stored.
    token: str


class MemberResponse(Output):
    user_id: UUID
    email: Email
    role: Role


class RoleChange(Input):
    role: BodyRole
