from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import DB, OrgAccess, require
from app.api.errors import error_responses
from app.api.schemas.orgs import InvitationRequest, InvitationResponse, MemberResponse, RoleChange
from app.core.security import require_browser_mutation
from app.core.settings import Settings
from app.domain import membership
from app.domain.policy import Permission, Role

router = APIRouter(
    prefix="/orgs/{org}", tags=["organizations"], responses=error_responses(401, 403, 404, 422),
)
Viewer = Annotated[OrgAccess, Depends(require(Permission.VIEW))]
MemberAdmin = Annotated[OrgAccess, Depends(require(Permission.MANAGE_MEMBERS))]


@router.post(
    "/invitations",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(409),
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


@router.patch(
    "/members/{user_id}", dependencies=[Depends(require_browser_mutation)],
    responses=error_responses(409),
)
def change_role(user_id: UUID, body: RoleChange, access: MemberAdmin, db: DB) -> MemberResponse:
    changed = membership.change_role(
        db, org_id=access.org.id, actor_id=access.user.id, user_id=user_id, role=body.role
    )
    return MemberResponse(
        user_id=changed.user_id, email=changed.user.normalized_email, role=Role(changed.role)
    )
