"""The interaction summaries: every agent session that ended leaves one entry, made by the platform from its records
without a model. A loop looks for the ended sessions each minute. It waits a while for a session's write-up, so that
the summary can link the resolution, and for a command that still runs.

What people and agents wrote is redacted against the whole vault, and its secret-like text masked, before the layout
folds and cuts it: half a secret, or one whose spaces were folded, is recognised by nothing. The entry's own save then
redacts the laid out text again. While the vault door does not answer, nothing is written and the sessions stay due.
Nothing here logs a message, a command or a title."""

import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, and_, exists, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.changed import write_up_owed
from app.agents.models import PROPOSAL_TOOLS, AgentMessage, AgentSession, AgentWriteUp, ToolCall
from app.agents.sessions_service import TITLE_LENGTH
from app.agents.worker.store import read_totals
from app.approvals.models import Approval, Execution
from app.audit import AuditChainBusy
from app.core.db import SessionLocal
from app.inventory.models import Server
from app.kb import loops, service
from app.kb.models import SUMMARY, KbEntry, KbVersion, KbWorked
from app.kb.schemas import MAX_BODY, MAX_SERVERS
from app.kb.service import Draft, PlatformAuthor
from app.kb.summary_text import Record, Step, layout
from app.vault import secret_scan
from app.vault.crypto import VaultError
from app.vault.door import door

logger = logging.getLogger(__name__)

WAIT = timedelta(minutes=30)  # the longest a summary waits for the session's write-up, or for a command to end
BATCH = 20  # the most summaries of one pass
EVERY = 60
UNTITLED = "Agent session"
UNAVAILABLE = "redaction_unavailable"  # service.create's refusal when the vault door does not answer
TEXTS_PER_CALL = 5  # the vault door's limit
BETWEEN = "\x00"  # joins texts for the vault door: no text and no secret holds one
OUTCOMES = {"run": "ran", "pending": "not finished"}


def _due() -> Select:
    """The IDs of the sessions whose summary may be written now, the oldest end first."""
    of_session = AgentWriteUp.session_id == AgentSession.id
    writing = exists().where(of_session, AgentWriteUp.state == "running")
    working = exists().where(ToolCall.session_id == AgentSession.id, ToolCall.state == "pending")
    return (
        select(AgentSession.id)
        .where(
            AgentSession.ended_at.is_not(None),
            AgentSession.summary_state == "due",
            ~writing,
            or_(and_(~write_up_owed(AgentSession.id), ~working), AgentSession.ended_at < func.now() - WAIT),
        )
        .order_by(AgentSession.ended_at, AgentSession.id)
    )


async def run_pass(sessions: async_sessionmaker[AsyncSession] = SessionLocal) -> int:
    """Writes the summaries that are due, at most BATCH, each in a transaction of its own. Returns how many it wrote:
    none while another backend works."""
    async with loops.one_at_a_time(sessions, loops.SUMMARIES) as taken:
        return await _pass(sessions) if taken else 0


async def _pass(sessions: async_sessionmaker[AsyncSession]) -> int:
    written = 0
    tried: list[UUID] = []  # each once, so that those that fail never keep the others from their turn
    while written < BATCH:
        async with sessions() as db:
            due = _due().where(AgentSession.id.not_in(tried)).limit(1)
            session_id = await db.scalar(due)
        if session_id is None:
            break
        tried.append(session_id)
        try:
            written += await _write(sessions, session_id)
            continue
        except HTTPException as refused:
            if refused.detail == UNAVAILABLE:
                logger.warning("the vault door does not answer: the interaction summaries wait")
                break
            reason = refused.detail if isinstance(refused.detail, str) else refused.detail["reason"]
        except AuditChainBusy:
            raise
        except Exception as error:  # its text may hold the session's
            reason = type(error).__name__
        logger.error("no interaction summary for session=%s (%s)", session_id, reason)
    return written


async def _write(sessions: async_sessionmaker[AsyncSession], session_id: UUID) -> bool:
    """Writes the session's summary, unless it is no longer due once its row is locked."""
    async with sessions() as db:
        session = await db.scalar(select(AgentSession).where(AgentSession.id == session_id).with_for_update())
        if await db.scalar(_due().where(AgentSession.id == session_id)) is None:
            return False
        record = await _record(db, session)
        server_ids, group_ids = await _touched(db, session_id)
        draft = Draft(_title(session, record), layout(record), [], server_ids[:MAX_SERVERS])
        session.summary_state = "written"  # before the entry, whose event holds the audit chain until the commit
        await service.create(db, PlatformAuthor(session, group_ids), None, SUMMARY, draft)
        await db.commit()
    return True


def _title(session: AgentSession, record: Record) -> str:
    """The session's title, made again from its first message after redaction: its own was folded and cut before one,
    so it may hold a part of a secret that no redaction recognises."""
    if session.title is None or not record.asked:
        return session.title or UNTITLED
    return " ".join(record.asked[0].split())[:TITLE_LENGTH] or UNTITLED


async def _record(db: AsyncSession, session: AgentSession) -> Record:
    """What the platform's records say of the session."""
    messages = (
        select(AgentMessage.content["text"].astext)
        .where(AgentMessage.session_id == session.id, AgentMessage.role == "user")
        .order_by(AgentMessage.seq)
    )
    reason = (
        select(AgentMessage.content["reason"].astext)
        .where(
            AgentMessage.session_id == session.id,
            AgentMessage.role == "system",
            AgentMessage.content["event"].astext == "session_ended",
        )
        .order_by(AgentMessage.seq.desc())
        .limit(1)
    )
    input_tokens, output_tokens, cost = await read_totals(db, session.id)
    return Record(
        asked=tuple(await _redacted(list(await db.scalars(messages)))),
        done=await _done(db, session.id),
        ended_reason=await db.scalar(reason) or "Ended",
        ended_at=session.ended_at,
        resolutions=await _resolutions(db, session.id),
        profile=session.profile_name,
        model=session.model,
        minutes=(session.ended_at - session.started_at) // timedelta(minutes=1),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_microusd=cost,
    )


async def _done(db: AsyncSession, session_id: UUID) -> tuple[Step, ...]:
    """The calls that asked to touch a server, the oldest first, each with the commands that ran for it."""
    calls = list(
        await db.scalars(
            select(ToolCall)
            .where(ToolCall.session_id == session_id, ToolCall.tool.in_(PROPOSAL_TOOLS))
            .order_by(ToolCall.created_at, ToolCall.id)
        )
    )
    columns = (
        Execution.tool_call_id,
        Execution.server_name,
        Execution.kind,
        Execution.command,
        Execution.finished_at,
        Execution.exit_status,
        Execution.timed_out,
        Execution.error,
    )
    executions = (
        await db.execute(
            select(*columns)
            .join(ToolCall, ToolCall.id == Execution.tool_call_id)
            .where(ToolCall.session_id == session_id)
            .order_by(Execution.started_at, Execution.id)
        )
    ).all()
    commands = await _redacted([_command(ran) for ran in executions])
    asked = (
        await db.execute(
            select(Approval.tool_call_id, Approval.server_name)
            .join(ToolCall, ToolCall.id == Approval.tool_call_id)
            .where(ToolCall.session_id == session_id)
            .order_by(func.lower(Approval.server_name))
        )
    ).all()
    steps = []
    for call in calls:
        own = [(ran, command) for ran, command in zip(executions, commands, strict=True) if ran.tool_call_id == call.id]
        names = [ran.server_name for ran, _ in own] + [row.server_name for row in asked if row.tool_call_id == call.id]
        servers = list(dict.fromkeys(names or _named(call.arguments)))
        several = len(servers) > 1
        steps.append(
            Step(
                what=f"{call.tool} on {', '.join(servers)}" if servers else call.tool,
                commands=tuple(
                    (command, f"{_result(ran)} on {ran.server_name}" if several else _result(ran))
                    for ran, command in own
                ),
                outcome=OUTCOMES.get(call.state, call.state),
            )
        )
    return tuple(steps)


def _command(ran) -> str:
    """A command as it ran. Of a file write only its path: its text is the file's, and the chat shows it."""
    return json.loads(ran.command)["path"] if ran.kind == "file_write" else ran.command


def _result(ran) -> str:
    if ran.finished_at is None:
        return "not finished"
    if ran.error is not None:
        return f"failed: {ran.error}"
    return "timed out" if ran.timed_out else f"exit {ran.exit_status}"


def _named(arguments: dict) -> list[str]:
    """The servers a call named that never became a proposal: its arguments are as the agent sent them, unchecked."""
    servers = arguments.get("servers", arguments.get("server"))
    return [name for name in (servers if isinstance(servers, list) else [servers]) if isinstance(name, str)]


async def _redacted(texts: Sequence[str]) -> list[str]:
    """The texts, whole, without the vault's secrets and with their secret-like text masked. Several go to the vault
    door as one, as a call of it opens every secret and takes few texts."""
    packs: list[str] = []
    for text in texts:
        if packs and len(packs[-1]) + len(BETWEEN) + len(text) <= MAX_BODY:
            packs[-1] += BETWEEN + text
        else:
            packs.append(text)
    redacted: list[str] = []
    for start in range(0, len(packs), TEXTS_PER_CALL):
        try:
            answers, _ = await door().redact_vault(packs[start : start + TEXTS_PER_CALL])
        except VaultError:
            raise HTTPException(503, UNAVAILABLE) from None
        redacted += [text for answer in answers for text in answer.split(BETWEEN)]
    return [secret_scan.mask(text)[0] for text in redacted]


async def _resolutions(db: AsyncSession, session_id: UUID) -> tuple[tuple[UUID, str, bool], ...]:
    """The resolutions the session wrote or reported as worked, and which of them it reported."""
    wrote = exists().where(KbVersion.entry_id == KbEntry.id, KbVersion.agent_session_id == session_id)
    worked = exists().where(KbWorked.entry_id == KbEntry.id, KbWorked.session_id == session_id)
    query = (
        select(KbEntry.id, KbEntry.title, worked)
        .where(KbEntry.type == "resolution", or_(wrote, worked))
        .order_by(KbEntry.created_at, KbEntry.id)
    )
    return tuple((entry_id, title, has_worked) for entry_id, title, has_worked in await db.execute(query))


async def _touched(db: AsyncSession, session_id: UUID) -> tuple[list[UUID], tuple[UUID, ...]]:
    """The servers the session's commands ran on that still exist, the first used first, and the groups it touched:
    those of these servers now, and those it wrote entries in."""
    servers = (
        await db.execute(
            select(Server.id, Server.server_group_id)
            .join(Execution, Execution.server_id == Server.id)
            .join(ToolCall, ToolCall.id == Execution.tool_call_id)
            .where(ToolCall.session_id == session_id)
            .group_by(Server.id)
            .order_by(func.min(Execution.started_at), Server.id)
        )
    ).all()
    written_in = await db.scalars(
        select(KbEntry.server_group_id)
        .join(KbVersion, KbVersion.entry_id == KbEntry.id)
        .where(KbVersion.agent_session_id == session_id, KbEntry.server_group_id.is_not(None))
    )
    groups = {server.server_group_id for server in servers} | set(written_in)
    return [server.id for server in servers], tuple(sorted(groups))


class SummaryLoop:
    async def run(self) -> None:
        """A pass, then again every EVERY seconds, until it is cancelled. A failed pass is logged, without the error's
        text, and the next one goes on."""
        while True:
            try:
                await run_pass()
            except (SQLAlchemyError, AuditChainBusy, OSError) as error:
                logger.error("the pass over the interaction summaries failed (%s)", type(error).__name__)
            await asyncio.sleep(EVERY)
