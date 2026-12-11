"""The routes under /api/server-groups/{group_id}/agent-profiles: the Owner reads and sets which agent profiles may
work on a server group's servers, every one or only those listed."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import require_owner
from app.agents import actions
from app.agents.models import AgentProfile, ServerGroupAgentProfile
from app.agents.schemas import GroupRuleIn, GroupRuleOut, GroupRuleProfile
from app.audit import Target, audited, changes, record
from app.auth.deps import CurrentUser
from app.auth.service import actor_of, auth_event
from app.core.db import DbSession
from app.inventory.models import ServerGroup

router = APIRouter()


async def _listed(db: AsyncSession, group_id: UUID) -> set[UUID]:
    query = select(ServerGroupAgentProfile.agent_profile_id).where(ServerGroupAgentProfile.server_group_id == group_id)
    return set((await db.scalars(query)).all())


async def _rule_of(db: AsyncSession, group: ServerGroup) -> GroupRuleOut:
    profiles = (await db.scalars(select(AgentProfile).order_by(func.lower(AgentProfile.name), AgentProfile.id))).all()
    listed = await _listed(db, group.id)
    return GroupRuleOut(
        rule=group.agent_profile_rule,
        profiles=[
            GroupRuleProfile(
                id=p.id,
                name=p.name,
                model=p.model,
                allowed=group.agent_profile_rule == "all" or p.id in listed,
            )
            for p in profiles
        ],
    )


def _audited(rule: str, profile_ids: set[UUID]) -> dict:
    return {"rule": rule, "profile_ids": sorted(str(i) for i in profile_ids)}


@router.get("/server-groups/{group_id}/agent-profiles", dependencies=[Depends(require_owner)])
async def get_group_rule(group_id: UUID, db: DbSession) -> GroupRuleOut:
    group = await db.get(ServerGroup, group_id)
    if group is None:
        raise HTTPException(404, "not_found")
    return await _rule_of(db, group)


@router.put(
    "/server-groups/{group_id}/agent-profiles",
    dependencies=[Depends(require_owner), audited(actions.SERVER_GROUP_AGENT_PROFILES_CHANGED)],
)
async def set_group_rule(
    group_id: UUID, body: GroupRuleIn, request: Request, db: DbSession, user: CurrentUser
) -> GroupRuleOut:
    """Replaces the group's rule and its list. An unknown profile: 422. Nothing differs: 409."""
    group = await db.scalar(select(ServerGroup).where(ServerGroup.id == group_id).with_for_update())
    if group is None:
        raise HTTPException(404, "not_found")
    wanted = set(body.profile_ids)
    if wanted:
        known = set((await db.scalars(select(AgentProfile.id).where(AgentProfile.id.in_(wanted)))).all())
        if known != wanted:
            raise HTTPException(422, "unknown_profile")
    old = await _listed(db, group.id)
    change = changes(_audited(group.agent_profile_rule, old), _audited(body.rule, wanted))
    if change is None:
        raise HTTPException(409, "no_change")
    group.agent_profile_rule = body.rule
    await db.execute(delete(ServerGroupAgentProfile).where(ServerGroupAgentProfile.server_group_id == group.id))
    db.add_all(ServerGroupAgentProfile(server_group_id=group.id, agent_profile_id=i) for i in wanted)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SERVER_GROUP_AGENT_PROFILES_CHANGED,
            actor_of(user),
            mfa=True,
            target=Target(type="server_group", id=str(group.id), name=group.name),
            change=change,
        ),
    )
    return await _rule_of(db, group)
