"""The routes of approvals: who sees a group reads its approval policy, and the Owner sets it."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select

from app.access.deps import require_group_visible, require_owner
from app.approvals import actions
from app.approvals.policy import apply, policy_of
from app.approvals.schemas import ApprovalPolicy
from app.audit import Target, audited, changes, record
from app.auth.deps import CurrentUser
from app.auth.service import actor_of, auth_event
from app.core.db import DbSession
from app.inventory.models import ServerGroup

router = APIRouter(tags=["approvals"])


@router.get("/server-groups/{group_id}/approval-policy", dependencies=[Depends(require_group_visible())])
async def read_approval_policy(group_id: UUID, db: DbSession) -> ApprovalPolicy:
    """The group's approval policy. Not audited: it only reads."""
    group = await db.get(ServerGroup, group_id)
    if group is None:
        raise HTTPException(404, "not_found")
    return policy_of(group)


@router.put(
    "/server-groups/{group_id}/approval-policy",
    dependencies=[Depends(require_owner), audited(actions.APPROVAL_POLICY_CHANGED)],
)
async def set_approval_policy(
    group_id: UUID, body: ApprovalPolicy, request: Request, db: DbSession, user: CurrentUser
) -> ApprovalPolicy:
    """Replaces the group's approval policy. Nothing differs: 409."""
    group = await db.scalar(select(ServerGroup).where(ServerGroup.id == group_id).with_for_update())
    if group is None:
        raise HTTPException(404, "not_found")
    change = changes(policy_of(group).model_dump(mode="json"), body.model_dump(mode="json"))
    if change is None:
        raise HTTPException(409, "no_change")
    apply(group, body)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.APPROVAL_POLICY_CHANGED,
            actor_of(user),
            mfa=True,
            target=Target(type="server_group", id=str(group.id), name=group.name),
            change=change,
        ),
    )
    return policy_of(group)
