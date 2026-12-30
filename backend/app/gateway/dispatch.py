"""One tool call, after the door has checked the session token, the agent session and the person (steps 1 to 3):

4. the arguments, checked against the tool's schema;
5. the risk class, from the gateway's own table of tools;
6. the read, limited to what the person sees;
7. the record: one tool_calls row and one audit event in one transaction, the event last;
8. the answer, only after the commit.

This is the only writer of tool_calls. A call whose record cannot be written gets no data: a tool call never answers
without its record. A tool can say what of its arguments the row and the event keep. The log holds the agent session,
the tool, the outcome and the duration, never a token, an argument's value or an answer."""

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.models import ToolCall
from app.audit import AuditChainBusy, Result, RiskClass, Source, record
from app.gateway import audit
from app.gateway.classifier import DecisionModel
from app.gateway.executor_door import ExecutorDoor
from app.gateway.identity import NOT_VISIBLE, Identity
from app.inventory.models import Server

if TYPE_CHECKING:
    from app.gateway.embedding import EmbeddingModels
    from app.gateway.proposals import Plan

logger = logging.getLogger("app.gateway")

UNKNOWN_TOOL = "unknown_tool"
INVALID_ARGUMENTS = "invalid_arguments"
RECORD_FAILED = "record_failed"
RECORD_ERRORS = (AuditChainBusy, SQLAlchemyError, OSError)


@dataclass(frozen=True)
class ToolResult:
    answer: dict[str, Any]  # JSON-ready: times are already strings
    counts: dict[str, int | str]  # what the answer holds, for the event: {"servers": 3}
    truncated: bool = False
    server: Server | None = None  # the one server the call named, for the event's target and group
    group_id: UUID | None = None  # the group the call was about, when it named no single server
    recorded: dict[str, Any] = field(default_factory=dict)  # what the tool learned of its arguments, kept with them


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    arguments: type[BaseModel]  # extra="forbid"
    risk_class: RiskClass  # with `plan`, only the default: the call takes its strictest step's class
    run: Callable[[AsyncSession, Identity, Any, datetime], Awaitable[ToolResult]] | None = None
    # A reason more precise than invalid_arguments for some validation errors, or None to keep invalid_arguments.
    refusal_of: Callable[[ValidationError], str | None] | None = None
    # A tool that proposes work on servers has a plan instead of `run`: its steps, which people approve.
    plan: Callable[[AsyncSession, Identity, Any, DecisionModel | None], Awaitable["Plan"]] | None = None
    # A read tool that needs the call's context has this instead of `run`.
    run_in: Callable[[AsyncSession, Identity, Any, datetime, "CallContext"], Awaitable[ToolResult]] | None = None
    # What of the arguments as sent is kept in the row and the event; without it, all of them. It must take any
    # arguments, also ones the schema refuses. For `run` and `run_in`: a proposal keeps its arguments whole.
    recorded: Callable[[dict[str, Any]], dict[str, Any]] | None = None


class ToolRefused(Exception):
    """The tool cannot answer. `blocked` when the call named a server, or an entry of the knowledge base, that the
    session may not work on: the agent gets the reason, as for one that does not exist, and the record says it was
    blocked, with `detail` saying why. `group_id` is the group the call was about, when it named no single server.
    `answer` holds more JSON-ready fields for the agent, beside the reason."""

    def __init__(
        self,
        reason: str,
        *,
        blocked: bool = False,
        server: Server | None = None,
        detail: str = NOT_VISIBLE,
        entry_id: UUID | None = None,
        group_id: UUID | None = None,
        answer: dict[str, Any] | None = None,
    ):
        super().__init__(reason)
        self.reason = reason
        self.blocked = blocked
        self.server = server
        self.detail = detail
        self.entry_id = entry_id
        self.group_id = group_id
        self.answer = answer


@dataclass(frozen=True)
class CallContext:
    """What a call may need beyond its record. One that proposes work: the decision model now, the event the door sets
    when the caller goes away, and the executor's door. A read tool with `run_in`: the embedding model's settings."""

    model: DecisionModel | None
    caller_gone: asyncio.Event
    door: ExecutorDoor
    embedding: "EmbeddingModels | None" = None


@dataclass(frozen=True)
class Answer:
    ok: bool
    body: dict[str, Any] = field(default_factory=dict)  # the tool's answer, or {"error": reason} and more
    tool_call_id: UUID | None = None  # the call's tool_calls row; None when it wrote none (an unknown tool)


@dataclass(frozen=True)
class _Outcome:
    state: str
    detail: str | None
    action: str
    event_detail: dict[str, Any]
    server: Server | None
    answer: Answer
    group_id: UUID | None = None  # for the event's context, when there is no server
    recorded: dict[str, Any] = field(default_factory=dict)  # kept in the row with the arguments


def _tools() -> Mapping[str, ToolSpec]:
    from app.gateway.tools import TOOLS

    return TOOLS


async def call(
    sessions: async_sessionmaker[AsyncSession],
    identity: Identity,
    name: str,
    arguments: dict[str, Any] | None,
    source: Source,
    tools: Mapping[str, ToolSpec] | None = None,
    *,
    context: CallContext | None = None,
) -> Answer:
    started = time.monotonic()
    sent = arguments or {}
    spec = (_tools() if tools is None else tools).get(name)
    try:
        if spec is None:
            answer, outcome = await _unknown(sessions, identity, name, source), UNKNOWN_TOOL
        elif spec.plan is not None:
            from app.gateway import proposals

            if context is None:
                raise RuntimeError(f"{spec.name} proposes work and needs the call's context")
            answer, outcome = await proposals.propose(sessions, identity, spec, sent, source, context)
        else:
            answer, outcome = await _run(sessions, identity, spec, sent, source, context)
    except RECORD_ERRORS as exc:
        logger.warning("tool call session=%s tool=%s: the record failed: %s", identity.session_id, name[:64], exc)
        answer, outcome = Answer(False, {"error": RECORD_FAILED}), RECORD_FAILED
    logger.info(
        "tool call session=%s tool=%s outcome=%s ms=%d",
        identity.session_id,
        name[:64],
        outcome,
        (time.monotonic() - started) * 1000,
    )
    return answer


async def _unknown(sessions: async_sessionmaker[AsyncSession], identity: Identity, name: str, source: Source) -> Answer:
    """No row: the platform gave the call no risk class, and its name may not fit the column."""
    event = audit.tool_call_event(
        audit.TOOL_CALL_FAILED,
        identity,
        None,
        result=Result.FAILURE,
        risk_class=None,
        server=None,
        detail={"tool": name[:64], "reason": UNKNOWN_TOOL},
        source=source,
    )
    async with sessions() as db:
        try:
            await record(db, event)
            await db.commit()
        except RECORD_ERRORS:
            await db.rollback()
            raise
    return Answer(False, {"error": UNKNOWN_TOOL})


async def _run(
    sessions: async_sessionmaker[AsyncSession],
    identity: Identity,
    spec: ToolSpec,
    sent: dict[str, Any],
    source: Source,
    context: CallContext | None,
) -> tuple[Answer, str]:
    now = datetime.now(UTC)
    kept = sent if spec.recorded is None else spec.recorded(sent)
    async with sessions() as db:
        try:
            outcome = await _outcome(db, identity, spec, sent, kept, now, context)
            arguments = kept | outcome.recorded
            row_id = await _write(
                db, identity, spec.name, arguments, spec.risk_class, outcome, outcome.group_id, source, now=now
            )
            await db.commit()
        except RECORD_ERRORS:
            await db.rollback()
            raise
    return dataclasses.replace(outcome.answer, tool_call_id=row_id), outcome.detail or outcome.state


async def _tool_call(
    db: AsyncSession,
    identity: Identity,
    spec_name: str,
    sent: dict[str, Any],
    risk_class: RiskClass,
    state: str,
    detail: str | None,
    *,
    finished_at: datetime | None,
) -> UUID:
    """Adds one tool_calls row and flushes it. Its transaction is the caller's."""
    row_id = uuid4()
    db.add(
        ToolCall(
            id=row_id,
            session_id=identity.session_id,
            tool=spec_name,
            arguments=sent,
            risk_class=risk_class.value,
            state=state,
            detail=detail,
            finished_at=finished_at,
        )
    )
    await db.flush()
    return row_id


async def _write(
    db: AsyncSession,
    identity: Identity,
    spec_name: str,
    sent: dict[str, Any],
    risk_class: RiskClass,
    outcome: _Outcome,
    group_id: UUID | None,
    source: Source,
    *,
    now: datetime | None = None,
) -> UUID:
    """Adds a finished call's row and its event, the event last: record() holds the audit chain lock until the
    caller's commit. `group_id` puts the server group in the event's context when the call names no single server."""
    row_id = await _tool_call(
        db, identity, spec_name, sent, risk_class, outcome.state, outcome.detail, finished_at=now or datetime.now(UTC)
    )
    event = audit.tool_call_event(
        outcome.action,
        identity,
        row_id,
        result=Result.SUCCESS if outcome.state == "run" else Result.FAILURE,
        risk_class=risk_class,
        server=outcome.server,
        detail=outcome.event_detail,
        source=source,
        group_id=group_id,
    )
    await record(db, event)
    return row_id


async def finish(
    db: AsyncSession,
    identity: Identity,
    tool_call_id: UUID,
    spec_name: str,
    risk_class: RiskClass,
    outcome: _Outcome,
    group_id: UUID | None,
    source: Source,
) -> None:
    """Ends a pending call's row with the outcome and adds its event, the event last: record() holds the audit chain
    lock until the caller's commit."""
    await db.execute(
        update(ToolCall)
        .where(ToolCall.id == tool_call_id)
        .values(state=outcome.state, detail=outcome.detail, finished_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    event = audit.tool_call_event(
        outcome.action,
        identity,
        tool_call_id,
        result=Result.SUCCESS if outcome.state == "run" else Result.FAILURE,
        risk_class=risk_class,
        server=outcome.server,
        detail=outcome.event_detail,
        source=source,
        group_id=group_id,
    )
    await record(db, event)


def invalid_outcome(spec: ToolSpec, sent: dict[str, Any], error: ValidationError) -> _Outcome:
    """Arguments the tool's schema refused: failed, with only the arguments' names in the event."""
    reason = (spec.refusal_of(error) if spec.refusal_of is not None else None) or INVALID_ARGUMENTS
    return _Outcome(
        state="failed",
        detail=reason,
        action=audit.TOOL_CALL_FAILED,
        event_detail={"tool": spec.name, "reason": reason, "arguments": sorted(sent)},
        server=None,
        answer=Answer(False, {"error": reason}),
    )


def refused_outcome(spec_name: str, refused: ToolRefused) -> _Outcome:
    """A tool that cannot answer: failed with its reason, or blocked for a server or an entry the session may not work
    on."""
    answer = Answer(False, {"error": refused.reason, **(refused.answer or {})})
    if refused.blocked:
        if refused.entry_id is not None:
            named = {"entry_id": str(refused.entry_id)}
        else:
            named = {"server_id": str(refused.server.id) if refused.server is not None else None}
        return _Outcome(
            state="blocked",
            detail=refused.detail,
            action=audit.TOOL_CALL_BLOCKED,
            event_detail={"tool": spec_name, "reason": refused.detail, **named},
            server=refused.server,
            answer=answer,
            group_id=refused.group_id,
        )
    return _Outcome(
        state="failed",
        detail=refused.reason,
        action=audit.TOOL_CALL_FAILED,
        event_detail={"tool": spec_name, "reason": refused.reason},
        server=refused.server,
        answer=answer,
        group_id=refused.group_id,
    )


async def _outcome(
    db: AsyncSession,
    identity: Identity,
    spec: ToolSpec,
    sent: dict[str, Any],
    kept: dict[str, Any],
    now: datetime,
    context: CallContext | None,
) -> _Outcome:
    """Runs a read tool on the arguments as sent. `kept` is what is recorded of them."""
    try:
        args = spec.arguments.model_validate(sent)
    except ValidationError as error:
        return invalid_outcome(spec, kept, error)
    try:
        if spec.run_in is None:
            result = await spec.run(db, identity, args, now)
        elif context is None:
            raise RuntimeError(f"{spec.name} needs the call's context")
        else:
            result = await spec.run_in(db, identity, args, now, context)
    except ToolRefused as refused:
        return refused_outcome(spec.name, refused)
    checked = args.model_dump(mode="json", exclude_none=True) if spec.recorded is None else kept
    return _Outcome(
        state="run",
        detail=None,
        action=audit.TOOL_CALL_RUN,
        event_detail={
            "tool": spec.name,
            "arguments": checked | result.recorded,
            **result.counts,
            "truncated": result.truncated,
        },
        server=result.server,
        answer=Answer(True, result.answer),
        group_id=result.group_id,
        recorded=result.recorded,
    )
