"""Shared helpers of the agents' tests: a profile's body as the Settings page sends it, a profile inserted as the
owner, with its provider key sealed as the API seals it, agent sessions, their transcripts and their write-ups written
and read as the owner, a driver's turn with a session token signed with the gateway tests' key, and the runner's and
the worker's checks of what a turn wrote."""

import asyncio
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from conftest import owner_session
from gateway_helpers import TEST_KEY
from sqlalchemy import func, select

from app.agents.driver import ProfileNow, Turn
from app.agents.models import AgentMessage, AgentProfile, AgentSession, AgentWriteUp, ToolCall
from app.approvals.models import Approval
from app.gateway import tokens
from app.vault.sealing import seal_value
from app.vault.value import SecretValue

ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
ASK = ("user", {"text": "How are the servers?"})
LIST_SERVERS = {"tool_calls": [{"name": "list_servers", "arguments": {}}]}


def proposing(command: str) -> dict:
    return {"tool_calls": [{"name": "run_command", "arguments": {**ASKED, "servers": ["app-1"], "command": command}}]}


def profile_body(**over: Any) -> dict[str, Any]:
    """The whole profile of POST and PUT /api/agent-profiles, with no key; `over` replaces fields."""
    return {
        "name": "Claude via OpenRouter",
        "backend": "litellm",
        "model": "openrouter/anthropic/claude-sonnet-4.5",
        "api_base": None,
        "system_instructions": "Answer briefly.",
        "timeout_seconds": 600,
        "max_commands": 20,
        "token_budget": 2_000_000,
    } | over


async def make_profile(
    name: str = "probe",
    *,
    model: str = "openai/megoo-stub",
    api_base: str | None = None,
    key: str | None = None,
    system_instructions: str | None = None,
    timeout_seconds: int | None = 600,
    max_commands: int | None = 20,
    token_budget: int | None = 2_000_000,
) -> UUID:
    """Inserts a LiteLLM profile as the owner and returns its ID. `key` is sealed with the purpose agent-key, bound to
    the profile."""
    profile_id = uuid4()
    async with owner_session() as session:
        session.add(
            AgentProfile(
                id=profile_id,
                name=name,
                backend="litellm",
                model=model,
                api_base=api_base,
                api_key=None if key is None else await seal_value(session, "agent-key", profile_id, key.encode()),
                key_changed_at=None if key is None else func.now(),
                system_instructions=system_instructions,
                timeout_seconds=timeout_seconds,
                max_commands=max_commands,
                token_budget=token_budget,
            )
        )
        await session.commit()
    return profile_id


async def make_session(
    user_id: UUID,
    profile_id: UUID | None,
    *rows: tuple[str, dict[str, Any]],
    backend: str = "litellm",
    title: str = "How are the servers?",
) -> UUID:
    """Inserts, as the owner, an agent session of the person on the profile, with its transcript `rows` of (role,
    content) in order (a user row has the person as its author), and returns its ID."""
    session_id = uuid4()
    async with owner_session() as session:
        session.add(
            AgentSession(
                id=session_id,
                user_id=user_id,
                agent_profile_id=profile_id,
                profile_name="probe",
                backend=backend,
                model=None if backend == "acp" else "openai/megoo-stub",
                title=title,
            )
        )
        await session.flush()
        for role, content in rows:
            await add_row(session_id, role, content, user_id=user_id, session=session)
        await session.commit()
    return session_id


async def make_write_up(
    session_id: UUID,
    state: str = "running",
    attempt: int = 1,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    entry_id: UUID | None = None,
    entry_version: int | None = None,
    reason: str | None = None,
    **usage: int,
) -> UUID:
    """Inserts a write-up of the agent session as the owner and returns its ID. It started now unless told, and one
    that is not running finished when it started unless told. `usage` sets its tokens and cost."""
    write_up_id = uuid4()
    started_at = started_at or datetime.now(UTC)
    if state != "running":
        finished_at = finished_at or started_at
    async with owner_session() as session:
        session.add(
            AgentWriteUp(
                id=write_up_id,
                session_id=session_id,
                state=state,
                reason=reason,
                attempt=attempt,
                started_at=started_at,
                finished_at=finished_at,
                entry_id=entry_id,
                entry_version=entry_version,
                **usage,
            )
        )
        await session.commit()
    return write_up_id


async def add_row(
    session_id: UUID, role: str, content: dict[str, Any], *, user_id: UUID | None = None, session=None
) -> None:
    """Adds one row to the transcript as the owner; a user row is written by `user_id`."""
    row = AgentMessage(
        session_id=session_id, role=role, content=content, author_id=user_id if role == "user" else None
    )
    if session is not None:
        session.add(row)
        await session.flush()
        return
    async with owner_session() as own:
        own.add(row)
        await own.commit()


async def transcript_of(session_id: UUID) -> list[AgentMessage]:
    """The session's transcript, read as the owner, in seq order."""
    async with owner_session() as session:
        query = select(AgentMessage).where(AgentMessage.session_id == session_id).order_by(AgentMessage.seq)
        return list((await session.scalars(query)).all())


def profile_now(api_base: str | None, **over: Any) -> ProfileNow:
    """A LiteLLM profile as a turn sees it, with the model at `api_base`; `over` replaces fields."""
    return replace(
        ProfileNow(
            id=uuid4(),
            name="probe",
            backend="litellm",
            model="openai/megoo-stub",
            api_base=api_base,
            key_set=False,
            system_instructions=None,
            timeout_seconds=600,
            max_commands=20,
            token_budget=2_000_000,
        ),
        **over,
    )


def turn_for(
    session_id: UUID,
    profile: ProfileNow,
    transcript: Sequence[tuple[int, str, Any]],
    url: str,
    model: str = "openai/megoo-stub",
    *,
    key: str | None = "sk-test",
    tokens_used: int = 0,
    model_timeout: float = 30,
    session_token: str | None = None,
) -> Turn:
    """The turn of the agent session on the gateway at `url`, with the profile running `model` with the provider key
    `key` (LiteLLM's openai provider wants one), and the session's token signed with TEST_KEY unless `session_token`
    replaces it."""
    return Turn(
        session_id=session_id,
        profile=replace(profile, model=model),
        provider_key=None if key is None else SecretValue(key.encode()),
        transcript=tuple(transcript),
        gateway_url=url,
        session_token=tokens.make(TEST_KEY, session_id) if session_token is None else session_token,
        tokens_used=tokens_used,
        model_timeout=model_timeout,
    )


async def owed(world, *rows, **profile) -> object:
    """An admin's session on a new profile at the stub, with a provider key unless told, owed its turn: the person's
    message, then `rows`."""
    stub, inventory, _ = world
    profile_id = await make_profile(api_base=stub.url, **{"key": "sk-provider", **profile})
    return await make_session(inventory.admin, profile_id, ASK, *rows)


async def roles_of(session_id) -> list[tuple[str, dict]]:
    return [(row.role, row.content) for row in await transcript_of(session_id)]


async def notes_of(session_id) -> list[dict]:
    return [content for role, content in await roles_of(session_id) if role == "system"]


async def tool_calls() -> list[ToolCall]:
    """The agents' tool calls, oldest first, without the worker's own recall before a turn."""
    async with owner_session() as session:
        query = select(ToolCall).where(ToolCall.tool != "recall").order_by(ToolCall.created_at)
        return list((await session.scalars(query)).all())


async def ended_at(session_id):
    async with owner_session() as session:
        return (await session.get(AgentSession, session_id)).ended_at


async def pending(timeout: float = 20) -> Approval:
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            rows = list((await session.scalars(select(Approval).where(Approval.state == "pending"))).all())
        if rows or time.monotonic() > deadline:
            [row] = rows
            return row
        await asyncio.sleep(0.1)
