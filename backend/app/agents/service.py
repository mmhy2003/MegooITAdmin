"""The agent profiles the Owner lists, creates, changes, deletes and tests, between the routes and the table. The
provider key is vault-held and never leaves: only the vault door opens it, for a Test; answers say only whether a key is
saved, and events say only whether it was set, kept, replaced or removed."""

import time
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import actions, model_client
from app.agents.models import AgentProfile, ServerGroupAgentProfile
from app.agents.schemas import AgentProfileIn, AgentProfileOut, AgentProfileTestOut
from app.audit import Result, Target, changes, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.db import flush_unique
from app.inventory.models import ServerGroup
from app.vault import keys
from app.vault.crypto import VaultError
from app.vault.door import door
from app.vault.sealing import seal_value

# The fields of a profile its events compare: every field but the key.
FIELDS = (
    "name",
    "backend",
    "agent",
    "model",
    "api_base",
    "system_instructions",
    "timeout_seconds",
    "max_commands",
    "token_budget",
)
NAME_KEY = "agent_profiles_name_key"
# The Test: the model is asked to call this harmless tool once.
TEST_TOOL = {
    "type": "function",
    "function": {
        "name": "report_ready",
        "description": "Reports that you can call tools.",
        "parameters": {"type": "object", "properties": {}},
    },
}
TEST_MESSAGES = [{"role": "user", "content": "Call the report_ready tool once."}]
TEST_TIMEOUT_SECONDS = 20.0


async def _seal(db: AsyncSession, profile_id: UUID, plain: str) -> bytes:
    """The key sealed to the vault for the profile. No master key registered: 503 vault_not_ready."""
    try:
        return await seal_value(db, "agent-key", profile_id, plain.encode())
    except keys.NoMasterKey:
        raise HTTPException(503, "vault_not_ready") from None


def _target(profile: AgentProfile) -> Target:
    return Target(type="agent_profile", id=str(profile.id), name=profile.name)


def _audited(profile: AgentProfile) -> dict[str, Any]:
    return {field: getattr(profile, field) for field in FIELDS}


async def _group_counts(db: AsyncSession) -> tuple[int, int, dict[UUID, int]]:
    """How many groups there are, how many are open to every profile, and per profile how many on the rule "listed"
    hold it."""
    total = await db.scalar(select(func.count()).select_from(ServerGroup))
    open_to_all = await db.scalar(
        select(func.count()).select_from(ServerGroup).where(ServerGroup.agent_profile_rule == "all")
    )
    listed = select(ServerGroupAgentProfile.agent_profile_id, func.count()).join(
        ServerGroup, ServerGroup.id == ServerGroupAgentProfile.server_group_id
    )
    listed = listed.where(ServerGroup.agent_profile_rule == "listed").group_by(ServerGroupAgentProfile.agent_profile_id)
    return total, open_to_all, dict((await db.execute(listed)).all())


def _out(profile: AgentProfile, counts: tuple[int, int, dict[UUID, int]]) -> AgentProfileOut:
    total, open_to_all, listed = counts
    return AgentProfileOut(
        id=profile.id,
        **_audited(profile),
        key_set=profile.api_key is not None,
        key_changed_at=profile.key_changed_at,
        groups_allowed=open_to_all + listed.get(profile.id, 0),
        groups_total=total,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


async def _check_name(db: AsyncSession, name: str, profile_id: UUID | None = None) -> None:
    """Another profile with the name, without regard to case: 409."""
    query = select(AgentProfile.id).where(func.lower(AgentProfile.name) == name.lower())
    if profile_id is not None:
        query = query.where(AgentProfile.id != profile_id)
    if await db.scalar(query) is not None:
        raise HTTPException(409, "name_taken")


async def _locked(db: AsyncSession, profile_id: UUID) -> AgentProfile:
    profile = await db.scalar(select(AgentProfile).where(AgentProfile.id == profile_id).with_for_update())
    if profile is None:
        raise HTTPException(404, "not_found")
    return profile


async def list_profiles(db: AsyncSession) -> list[AgentProfileOut]:
    """Every profile, by name without regard to case."""
    profiles = (await db.scalars(select(AgentProfile).order_by(func.lower(AgentProfile.name), AgentProfile.id))).all()
    counts = await _group_counts(db)
    return [_out(profile, counts) for profile in profiles]


async def create_profile(db: AsyncSession, request: Request, owner: User, body: AgentProfileIn) -> AgentProfileOut:
    await _check_name(db, body.name)
    if body.backend == "acp" and not body.api_key:
        raise HTTPException(409, "key_required")
    profile = AgentProfile(id=uuid4(), **{field: getattr(body, field) for field in FIELDS})
    if body.api_key:
        profile.api_key, profile.key_changed_at = await _seal(db, profile.id, body.api_key), func.now()
    db.add(profile)
    await flush_unique(db, NAME_KEY, "name_taken")
    await db.refresh(profile)
    out = _out(profile, await _group_counts(db))
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.AGENT_PROFILE_CREATED,
            actor_of(owner),
            mfa=True,
            target=_target(profile),
            detail={"key": "set" if body.api_key else "none"},
        ),
    )
    return out


async def update_profile(
    db: AsyncSession, request: Request, owner: User, profile_id: UUID, body: AgentProfileIn
) -> AgentProfileOut:
    profile = await _locked(db, profile_id)
    if body.backend != profile.backend:
        raise HTTPException(409, "backend_fixed")
    # The relay has a key to send for an ACP profile: a model server without one takes any text.
    if profile.backend == "acp" and (body.api_key == "" or (body.api_key is None and profile.api_key is None)):
        raise HTTPException(409, "key_required")
    if body.name.lower() != profile.name.lower():
        await _check_name(db, body.name, profile.id)
    before = _audited(profile)
    for field in FIELDS:
        setattr(profile, field, getattr(body, field))
    if body.api_key == "":
        profile.api_key, profile.key_changed_at, key = None, None, "removed"
    elif body.api_key is not None:
        profile.api_key, profile.key_changed_at, key = await _seal(db, profile.id, body.api_key), func.now(), "replaced"
    else:
        key = "kept"
    change = changes(before, _audited(profile))
    profile.updated_at = func.now()
    await flush_unique(db, NAME_KEY, "name_taken")
    await db.refresh(profile)
    out = _out(profile, await _group_counts(db))
    await record(
        db,
        auth_event(
            request,
            actions.AGENT_PROFILE_CHANGED,
            actor_of(owner),
            mfa=True,
            # The profile as it is named now; the change holds the old name.
            target=_target(profile),
            change=change,
            detail={"key": key},
        ),
    )
    return out


async def delete_profile(db: AsyncSession, request: Request, owner: User, profile_id: UUID) -> None:
    """Deletes the profile. Its sessions keep their rows, with no profile; the group rule's rows go with it."""
    profile = await _locked(db, profile_id)
    deleted = auth_event(request, actions.AGENT_PROFILE_DELETED, actor_of(owner), mfa=True, target=_target(profile))
    await db.delete(profile)
    await db.flush()
    await record(db, deleted)


async def test_profile(db: AsyncSession, request: Request, owner: User, profile_id: UUID) -> AgentProfileTestOut:
    """Asks the profile's model, with its key, to call the test tool once. A model that does not is an answer too, and
    is recorded."""
    profile = await db.scalar(select(AgentProfile).where(AgentProfile.id == profile_id))
    if profile is None:
        raise HTTPException(404, "not_found")
    started = time.monotonic()
    try:
        key = None if profile.api_key is None else (await door().agent_key(profile.id)).reveal().decode()
        answer = await model_client.complete(
            profile.model,
            profile.api_base,
            key,
            TEST_MESSAGES,
            [TEST_TOOL],
            TEST_TIMEOUT_SECONDS,
            retries=0,
            tool_choice="auto",
        )
    except VaultError:
        reason = "vault_unavailable"
    except model_client.ModelFailed as failed:
        reason = failed.reason
    else:
        called = any(call.name == TEST_TOOL["function"]["name"] for call in answer.tool_calls)
        reason = None if called else "no_tool_call"
    out = AgentProfileTestOut(ok=reason is None, ms=int((time.monotonic() - started) * 1000), reason=reason)
    await record(
        db,
        auth_event(
            request,
            actions.AGENT_PROFILE_TESTED,
            actor_of(owner),
            mfa=True,
            target=_target(profile),
            result=Result.SUCCESS if out.ok else Result.FAILURE,
            detail={"ok": out.ok, "reason": out.reason, "ms": out.ms},
        ),
    )
    return out
