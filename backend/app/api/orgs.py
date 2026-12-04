from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.deps import DB, OrgAccess, require
from app.core.security import require_browser_mutation
from app.core.settings import Settings
from app.domain import membership
from app.domain.policy import Permission, Role

router = APIRouter(prefix="/orgs/{org}", tags=["organizations"])
EMAIL_PATTERN = r"^[a-z0-9.!#$%&'*+/=?^_{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$"
Viewer = Annotated[OrgAccess, Depends(require(Permission.VIEW))]
MemberAdmin = Annotated[OrgAccess, Depends(require(Permission.MANAGE_MEMBERS))]


class InvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    email: str = Field(max_length=320, pattern=EMAIL_PATTERN)
    role: Role

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("role", mode="before")
    @classmethod
    def parse_role(cls, value: object) -> object:
        return Role(value) if isinstance(value, str) and value in Role else value


class InvitationResponse(BaseModel):
    id: UUID
    email: str
    role: Role
    expires_at: datetime
    # Shown once to the admin to share with the invitee; only its hash is stored.
    token: str


class MemberResponse(BaseModel):
    user_id: UUID
    email: str
    role: Role


class RoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


@router.post(
    "/invitations",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_browser_mutation)],
)
def invite(
    body: InvitationRequest, request: Request, response: Response, access: MemberAdmin, db: DB
) -> InvitationResponse:
    settings: Settings = request.app.state.settings
    issued = membership.create_invitation(
        db,
        org_id=access.org.id,
        actor_id=access.user.id,
        email=body.email,
        role=body.role,
        ttl_seconds=settings.invitation_ttl_seconds,
    )
    response.headers["Cache-Control"] = "no-store"
    invitation = issued.invitation
    return InvitationResponse(
        id=invitation.id,
        email=invitation.invited_email,
        role=Role(invitation.role),
        expires_at=invitation.expires_at,
        token=issued.token,
    )


@router.get("/members")
def members(access: Viewer, db: DB) -> list[MemberResponse]:
    return [
        MemberResponse(user_id=user.id, email=user.normalized_email, role=Role(row.role))
        for user, row in membership.list_members(db, access.org.id)
    ]


@router.patch("/members/{user_id}", dependencies=[Depends(require_browser_mutation)])
def change_role(user_id: UUID, body: RoleChange, access: MemberAdmin, db: DB) -> MemberResponse:
    changed = membership.change_role(
        db, org_id=access.org.id, actor_id=access.user.id, user_id=user_id, role=body.role
    )
    return MemberResponse(
        user_id=changed.user_id, email=changed.user.normalized_email, role=Role(changed.role)
    )
