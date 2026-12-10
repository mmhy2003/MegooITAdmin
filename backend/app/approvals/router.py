"""The routes of approvals: people read the proposals they may decide or that their own agent made; who sees a group
reads its approval policy, and the Owner sets it."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from app.access.deps import CurrentAccess, require_group_visible, require_owner
from app.approvals import actions, views
from app.approvals.policy import apply, policy_of
from app.approvals.schemas import ApprovalPolicy, ProposalOut, ProposalPage, ProposalState
from app.audit import Target, audited, changes, record
from app.auth.deps import CurrentUser
from app.auth.service import actor_of, auth_event
from app.core.db import DbSession
from app.inventory.models import ServerGroup

router = APIRouter(tags=["approvals"])


@router.get("/proposals")
async def list_proposals(
    db: DbSession,
    access: CurrentAccess,
    state: ProposalState | None = None,
    server_group_id: UUID | None = None,
    agent_session_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=views.PAGE_MAX)] = views.PAGE,
    before: datetime | None = None,
) -> ProposalPage:
    """The proposals the person may read, newest first. Not audited: it only reads."""
    return await views.list_proposals(db, access, state, server_group_id, agent_session_id, limit, before)


@router.get("/proposals/{proposal_id}")
async def read_proposal(proposal_id: UUID, db: DbSession, access: CurrentAccess) -> ProposalOut:
    """One proposal; 404 when the person may not read it, as for one that does not exist."""
    proposal = await views.read_proposal(db, access, proposal_id)
    if proposal is None:
        raise HTTPException(404, "not_found")
    return proposal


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
