"""The routes of remote access: the Owner sets each group's policy, and a person gives a group's second factor."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.access.deps import require_grant, require_owner
from app.access.permissions import Permission
from app.audit import Target, audited, changes, record
from app.auth import actions as auth_actions
from app.auth.deps import CurrentSession, CurrentUser
from app.auth.router import refused
from app.auth.service import Refusal, actor_of, auth_event
from app.core.db import DbSession
from app.inventory import service as inventory_service
from app.inventory.models import ServerGroup
from app.inventory.schemas import ServerGroupOut
from app.remote import actions, verification
from app.remote.policy import SessionPolicy, apply_policy, hours_problem, policy_of
from app.remote.schemas import SecondFactorIn, SecondFactorOut

router = APIRouter()


@router.put(
    "/server-groups/{group_id}/session-policy",
    dependencies=[Depends(require_owner), audited(actions.SERVER_GROUP_SESSION_POLICY_CHANGED)],
)
async def set_session_policy(
    group_id: UUID, body: SessionPolicy, request: Request, db: DbSession, user: CurrentUser
) -> ServerGroupOut:
    """Replaces the group's policy. Hours that cannot be used: 422 with the problem. Nothing differs: 409."""
    group = await db.scalar(select(ServerGroup).where(ServerGroup.id == group_id).with_for_update())
    if group is None:
        raise HTTPException(404, "not_found")
    if body.hours is not None and (problem := hours_problem(body.hours)) is not None:
        raise HTTPException(422, problem)
    old = policy_of(group)
    change = changes(old.model_dump(mode="json", by_alias=True), body.model_dump(mode="json", by_alias=True))
    if change is None:
        raise HTTPException(409, "no_change")
    apply_policy(group, body)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SERVER_GROUP_SESSION_POLICY_CHANGED,
            actor_of(user),
            mfa=True,
            target=Target(type="server_group", id=str(group.id), name=group.name),
            change=change,
        ),
    )
    return inventory_service._out(
        group,
        await inventory_service._member_count(db, group.id),
        await inventory_service._server_count(db, group.id),
        True,
    )


@router.post(
    "/server-groups/{group_id}/second-factor",
    response_model=SecondFactorOut,
    dependencies=[
        Depends(require_grant(Permission.CONNECT_SSH)),
        audited(auth_actions.MFA_USED, auth_actions.MFA_FAILED),
    ],
)
async def give_second_factor(
    group_id: UUID, body: SecondFactorIn, request: Request, db: DbSession, session: CurrentSession, user: CurrentUser
) -> SecondFactorOut | JSONResponse:
    """A current authenticator code opens the group's terminals to this browser for 10 minutes. A wrong code counts
    towards the account's lock: 401 wrong_code, locked or undecryptable."""
    result = await verification.verify_code(db, request, user, session.id, group_id, body.code)
    if isinstance(result, Refusal):
        return refused(result)
    return SecondFactorOut(fresh_until=result)
