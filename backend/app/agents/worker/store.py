"""What the worker reads and writes, as its own role: the session with its person, the profile, the transcript, the
session's tool calls and usage count, the transcript's new rows, each committed with its audit event, and the session's
write-ups. The profile, the person and the tool calls are read by the columns the role may select, never as whole rows:
it may not read a provider key."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import func

from app.agents import audit, prompt
from app.agents.changed import MAX_ATTEMPTS, last_change
from app.agents.driver import AgentSaid, ProfileNow, SandboxEnded, SandboxStarted, ToolAnswered
from app.agents.models import (
    KNOWLEDGE_GIVEN,
    TURN_END_EVENTS,
    AgentMessage,
    AgentProfile,
    AgentSession,
    AgentSessionUsage,
    AgentWriteUp,
    ToolCall,
)
from app.agents.transcript import totals
from app.audit import record
from app.auth.models import User

# The tools of a write-up that write: the last one that ran names the write-up's entry.
WRITING_TOOLS = ("kb_write", "resolution_worked")


@dataclass(frozen=True)
class SessionNow:
    id: UUID
    user_id: UUID
    person_name: str
    person_disabled: bool
    profile_id: UUID | None
    profile_name: str
    model: str | None
    title: str | None
    ended_at: datetime | None


async def read_session(db: AsyncSession, session_id: UUID) -> SessionNow | None:
    query = (
        select(AgentSession, User.name, User.disabled_at)
        .join(User, User.id == AgentSession.user_id)
        .where(AgentSession.id == session_id)
    )
    row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    session, person_name, disabled_at = row
    return SessionNow(
        id=session.id,
        user_id=session.user_id,
        person_name=person_name,
        person_disabled=disabled_at is not None,
        profile_id=session.agent_profile_id,
        profile_name=session.profile_name,
        model=session.model,
        title=session.title,
        ended_at=session.ended_at,
    )


async def read_profile(db: AsyncSession, profile_id: UUID) -> ProfileNow | None:
    query = select(
        AgentProfile.id,
        AgentProfile.name,
        AgentProfile.backend,
        AgentProfile.model,
        AgentProfile.api_base,
        AgentProfile.key_changed_at,
        AgentProfile.system_instructions,
        AgentProfile.timeout_seconds,
        AgentProfile.max_commands,
        AgentProfile.token_budget,
        AgentProfile.agent,
    ).where(AgentProfile.id == profile_id)
    row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    return ProfileNow(
        id=row.id,
        name=row.name,
        backend=row.backend,
        model=row.model,
        api_base=row.api_base,
        key_set=row.key_changed_at is not None,
        system_instructions=row.system_instructions,
        timeout_seconds=row.timeout_seconds,
        max_commands=row.max_commands,
        token_budget=row.token_budget,
        agent=row.agent,
    )


async def read_transcript(db: AsyncSession, session_id: UUID) -> tuple[tuple[int, str, Any], ...]:
    query = (
        select(AgentMessage.seq, AgentMessage.role, AgentMessage.content)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.seq)
    )
    return tuple((row.seq, row.role, row.content) for row in await db.execute(query))


async def read_totals(db: AsyncSession, session_id: UUID) -> tuple[int, int, int | None]:
    """The input and output tokens of the session's messages and write-ups so far, and their cost: None when no row
    has one."""
    messages, write_ups = (
        select(table.input_tokens, table.output_tokens, table.cost_microusd).where(table.session_id == session_id)
        for table in (AgentMessage, AgentWriteUp)
    )
    return totals((await db.execute(messages.union_all(write_ups))).all())


@dataclass(frozen=True)
class ToolCallSeen:
    id: UUID
    tool: str
    arguments: dict[str, Any]
    state: str
    created_at: datetime


async def read_tool_calls(db: AsyncSession, session_id: UUID) -> tuple[ToolCallSeen, ...]:
    """The session's tool calls as the gateway recorded them, oldest first."""
    query = (
        select(ToolCall.id, ToolCall.tool, ToolCall.arguments, ToolCall.state, ToolCall.created_at)
        .where(ToolCall.session_id == session_id)
        .order_by(ToolCall.created_at, ToolCall.id)
    )
    return tuple(
        ToolCallSeen(id=row.id, tool=row.tool, arguments=row.arguments, state=row.state, created_at=row.created_at)
        for row in await db.execute(query)
    )


async def read_usage(db: AsyncSession, session_id: UUID) -> tuple[int, int]:
    """The session's input and output tokens as the relay counted them: (0, 0) before it counted any."""
    query = select(AgentSessionUsage.input_tokens, AgentSessionUsage.output_tokens).where(
        AgentSessionUsage.session_id == session_id
    )
    row = (await db.execute(query)).one_or_none()
    return (0, 0) if row is None else (row.input_tokens, row.output_tokens)


async def _added(db: AsyncSession, row: AgentMessage) -> int:
    db.add(row)
    await db.flush()
    return row.seq


async def write_said(db: AsyncSession, s: SessionNow, said: AgentSaid) -> int:
    """The agent's answer, as an assistant row with its usage, and agent_message.sent, in one commit. Returns its
    seq."""
    content = {
        "text": said.text,
        "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in said.tool_calls],
    }
    seq = await _added(
        db,
        AgentMessage(
            session_id=s.id,
            role="assistant",
            content=content,
            input_tokens=said.input_tokens,
            output_tokens=said.output_tokens,
            cost_microusd=said.cost_microusd,
        ),
    )
    # record() last: it holds the audit chain lock until the commit.
    await record(db, audit.message_sent(s, seq, said))
    await db.commit()
    return seq


async def write_answered(db: AsyncSession, s: SessionNow, answered: ToolAnswered) -> int:
    """A tool's answer, as a tool row linked to its tool call. The gateway's tool_call event covers it."""
    content = {
        "call_id": answered.call_id,
        "tool": answered.tool,
        "is_error": answered.is_error,
        "answer": answered.answer,
        "nonce": answered.nonce,
    }
    seq = await _added(
        db, AgentMessage(session_id=s.id, role="tool", content=content, tool_call_id=answered.tool_call_id)
    )
    await db.commit()
    return seq


async def write_given(db: AsyncSession, s: SessionNow, entries: list[dict[str, Any]]) -> int:
    """What the platform gave the agent for the person's message, as a note. The gateway's tool_call event covers it.
    Returns its seq."""
    content = {"event": KNOWLEDGE_GIVEN, "reason": None, "nonce": prompt.new_nonce(), "entries": entries}
    seq = await _added(db, AgentMessage(session_id=s.id, role="system", content=content))
    await db.commit()
    return seq


async def write_note(
    db: AsyncSession, s: SessionNow, event: str, reason: str | None = None, *, end_session: bool = False
) -> int:
    """A note, with agent_session.turn_ended when it ends a turn; with `end_session`, the session ends too, with a
    session_ended note of the same reason and agent_session.ended. One commit. Returns the note's seq."""
    seq = await _added(db, AgentMessage(session_id=s.id, role="system", content={"event": event, "reason": reason}))
    if end_session and event != "session_ended":
        content = {"event": "session_ended", "reason": reason}
        await _added(db, AgentMessage(session_id=s.id, role="system", content=content))
    if end_session:
        await db.execute(
            update(AgentSession)
            .where(AgentSession.id == s.id)
            .values(ended_at=func.now())
            .execution_options(synchronize_session=False)
        )
    if event in TURN_END_EVENTS and event != "session_ended":
        await record(db, audit.turn_ended(s, event, reason))
    if end_session:
        await record(db, audit.session_ended(s, reason, await read_totals(db, s.id)))
    await db.commit()
    return seq


async def write_sandbox_event(db: AsyncSession, s: SessionNow, event: SandboxStarted | SandboxEnded) -> None:
    """A sandbox's start or end, as its audit event alone: the transcript gets no row."""
    if isinstance(event, SandboxStarted):
        await record(db, audit.sandbox_started(s, event.agent))
    else:
        await record(db, audit.sandbox_ended(s, event))
    await db.commit()


async def next_attempt(db: AsyncSession, session_id: UUID) -> int:
    """2 when the session's newest write-up failed at its first attempt and began after the last change, else 1."""
    query = (
        select(
            AgentWriteUp.state,
            AgentWriteUp.attempt,
            (AgentWriteUp.started_at >= last_change(AgentWriteUp.session_id)).label("since_the_change"),
        )
        .where(AgentWriteUp.session_id == session_id)
        .order_by(AgentWriteUp.started_at.desc())
        .limit(1)
    )
    newest = (await db.execute(query)).one_or_none()
    if newest is None or newest.state != "failed" or newest.attempt >= MAX_ATTEMPTS or not newest.since_the_change:
        return 1
    return newest.attempt + 1


async def begin_write_up(db: AsyncSession, s: SessionNow, attempt: int) -> UUID:
    """A running write-up of the session, committed: from then on its token works. Returns its ID."""
    write_up_id = uuid4()
    await db.execute(insert(AgentWriteUp).values(id=write_up_id, session_id=s.id, state="running", attempt=attempt))
    await db.commit()
    return write_up_id


async def add_write_up_usage(db: AsyncSession, write_up_id: UUID, said: AgentSaid) -> None:
    """Adds an answer's tokens and cost to the write-up's. An answer without a price leaves the cost as it is."""
    usage: dict[str, Any] = {
        "input_tokens": AgentWriteUp.input_tokens + said.input_tokens,
        "output_tokens": AgentWriteUp.output_tokens + said.output_tokens,
    }
    if said.cost_microusd is not None:
        usage["cost_microusd"] = func.coalesce(AgentWriteUp.cost_microusd, 0) + said.cost_microusd
    await _set_write_up(db, write_up_id, usage)
    await db.commit()


async def finish_write_up(
    db: AsyncSession, s: SessionNow, write_up_id: UUID, state: str, reason: str | None
) -> None:
    """Ends the write-up with agent_session.write_up_ended, in one commit. The entry is the one the gateway recorded
    for the last write since it began; with one the state is done, unless the write-up was stopped."""
    query = select(
        AgentWriteUp.attempt, AgentWriteUp.started_at, AgentWriteUp.input_tokens, AgentWriteUp.output_tokens
    )
    row = (await db.execute(query.where(AgentWriteUp.id == write_up_id))).one()
    written = await db.scalar(
        select(ToolCall.arguments)
        .where(
            ToolCall.session_id == s.id,
            ToolCall.state == "run",
            ToolCall.tool.in_(WRITING_TOOLS),
            ToolCall.created_at >= row.started_at,
        )
        .order_by(ToolCall.created_at.desc(), ToolCall.id)
        .limit(1)
    )
    entry_id = version = None
    if written is not None:
        entry_id, version = UUID(written["entry_id"]), written["version"]
        if state != "stopped":
            state, reason = "done", None
    ended = {"state": state, "reason": reason, "finished_at": func.now(), "entry_version": version}
    try:
        async with db.begin_nested():
            await _set_write_up(db, write_up_id, {**ended, "entry_id": entry_id})
    except IntegrityError:  # the entry was deleted meanwhile, as it would be after the end: ON DELETE SET NULL
        await _set_write_up(db, write_up_id, ended)
    event = audit.write_up_ended(
        s, state, reason, row.attempt, entry_id, version, row.input_tokens, row.output_tokens
    )
    await record(db, event)
    await db.commit()


async def _set_write_up(db: AsyncSession, write_up_id: UUID, values: dict[str, Any]) -> None:
    await db.execute(
        update(AgentWriteUp)
        .where(AgentWriteUp.id == write_up_id)
        .values(values)
        .execution_options(synchronize_session=False)
    )
