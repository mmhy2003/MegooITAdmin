"""The routes of remote access: the Owner sets each group's policy."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select

from app.access.deps import require_owner
from app.audit import Target, audited, changes, record
from app.auth.deps import CurrentUser
from app.auth.service import actor_of, auth_event
from app.core.db import DbSession
from app.inventory import service as inventory_service
from app.inventory.models import ServerGroup
from app.inventory.schemas import ServerGroupOut
from app.remote import actions
from app.remote.policy import SessionPolicy, apply_policy, hours_problem, policy_of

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
