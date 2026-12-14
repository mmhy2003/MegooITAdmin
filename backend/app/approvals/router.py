"""The routes of approvals: people read the proposals they may decide or that their own agent made, the Owner and the
group's Admins approve them or edit a step's command, and they or the session's own person reject them; who sees a
group reads its approval policy, and the Owner sets it."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.access.deps import CurrentAccess, require_group_visible, require_owner
from app.approvals import actions, inbox_live, service, views
from app.approvals.policy import apply, policy_of
from app.approvals.schemas import (
    ApprovalPolicy,
    ApproveIn,
    EditCommandIn,
    ProposalOut,
    ProposalPage,
    ProposalState,
    RejectIn,
)
from app.audit import Target, audited, changes, record
from app.auth import actions as auth_actions
from app.auth.deps import CurrentUser
from app.auth.router import refused
from app.auth.service import actor_of, auth_event
from app.core.db import DbSession
from app.inventory.models import ServerGroup

router = APIRouter(tags=["approvals"])


async def announce(db: DbSession) -> None:
    """Commits the decision, then tells the inbox sockets to look: a hint before the commit could make them read the
    old rows. audited() reads session.info, which survives the commit."""
    await db.commit()
    await inbox_live.changed()


@router.get("/proposals")
async def list_proposals(
    db: DbSession,
    access: CurrentAccess,
    state: ProposalState | None = None,
    server_group_id: UUID | None = None,
    agent_session_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=views.PAGE_MAX)] = views.PAGE,
    before: datetime | None = None,
    waiting: bool | None = None,
) -> ProposalPage:
    """The proposals the person may read, newest first; `waiting` keeps only the waiting ones, or only the others.
    Not audited: it only reads."""
    return await views.list_proposals(
        db, access, state, server_group_id, agent_session_id, limit, before, waiting=waiting
    )


@router.get("/proposals/{proposal_id}")
async def read_proposal(proposal_id: UUID, db: DbSession, access: CurrentAccess) -> ProposalOut:
    """One proposal; 404 when the person may not read it, as for one that does not exist."""
    proposal = await views.read_proposal(db, access, proposal_id)
    if proposal is None:
        raise HTTPException(404, "not_found")
    return proposal


@router.post(
    "/proposals/{proposal_id}/approve",
    response_model=ProposalOut,
    dependencies=[audited(actions.APPROVAL_GRANTED, auth_actions.MFA_USED, auth_actions.MFA_FAILED)],
)
async def approve_proposal(
    proposal_id: UUID, body: ApproveIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> ProposalOut | JSONResponse:
    """The Owner or an Admin of the proposal's group approves all of it. 409 when it can no longer be approved
    (withdrawn, server_removed, expired, already_decided) or needs another person (second_approver_needed); 403
    own_session_not_allowed when the group does not count the person's own session; 422 code_required. A wrong code
    counts towards the account's lock: 401 wrong_code or locked; 503 vault_unavailable, not counted."""
    refusal = await service.approve(db, request, user, access, proposal_id, body.code)
    if refusal is not None:
        return refused(refusal)
    await announce(db)
    proposal = await views.read_proposal(db, access, proposal_id)
    assert proposal is not None  # the service found it readable
    return proposal


@router.post(
    "/proposals/{proposal_id}/steps/{step}/command",
    response_model=ProposalOut,
    dependencies=[audited(actions.APPROVAL_EDITED)],
)
async def edit_command(
    proposal_id: UUID,
    step: int,
    body: EditCommandIn,
    request: Request,
    db: DbSession,
    user: CurrentUser,
    access: CurrentAccess,
) -> ProposalOut | JSONResponse:
    """The Owner or an Admin of the proposal's group changes a run_command step's command before approving. 409 when
    it can no longer be edited (withdrawn, server_removed, expired, already_decided) or is not a command the agent
    wrote (not_editable), or an allowlist entry covers the step on some of its servers (allowlisted); 404 for an
    unknown step; 422 {"reason": "forbidden", "rule"} for a forbidden command, which
    is recorded."""
    refusal = await service.edit_command(db, request, user, access, proposal_id, step, body.command)
    if refusal is not None:
        # Returned, not raised, so the transaction commits with the event of the refusal.
        return JSONResponse({"detail": refusal}, status_code=422)
    await announce(db)
    proposal = await views.read_proposal(db, access, proposal_id)
    assert proposal is not None  # the service found it readable
    return proposal


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=ProposalOut,
    dependencies=[audited(actions.APPROVAL_REJECTED)],
)
async def reject_proposal(
    proposal_id: UUID, body: RejectIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> ProposalOut:
    """The Owner, an Admin of the proposal's group or the person whose agent session made it rejects all of it, with
    a reason the agent is told. 409 withdrawn, or already_decided when no row waits for a decision."""
    await service.reject(db, request, user, access, proposal_id, body.reason)
    await announce(db)
    proposal = await views.read_proposal(db, access, proposal_id)
    assert proposal is not None  # the service found it readable
    return proposal


@router.post("/proposals/{proposal_id}/viewed", status_code=204)
async def proposal_viewed(
    proposal_id: UUID, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> None:
    """The person's approval card of a waiting proposal is on screen. The first time records approval.viewed; a
    repeat, a proposal that no longer waits or has lapsed records nothing. 404 when the person may not read it. No
    audited(): the service records the event itself, and most posts rightly record none."""
    await service.viewed(db, request, user, access, proposal_id)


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
