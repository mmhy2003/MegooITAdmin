"""One proposal, from its plan to its outcome. Before it waits, a tool's plan is checked, the allowlist is read, and
the tool call is recorded with one approval per step and server and the event approval.requested, in one transaction.
Then the call waits for people's decision, and once every approval is approved the steps run in order, one server
after the other, through the executor's door, stopping at the first failure. The run is shielded: a caller that goes
away once it started no longer stops it. The tool call's end and its event are one more transaction. After the commit
that records a proposal with approvals, and after the one that ends it, the approvals inbox is told to look.

A plan names servers of one group and ordered steps, each with its class. The secrets every step names must be usable
on every server; an agent session has at most MAX_PENDING proposals waiting, and at most its profile's max_commands
proposals since the person's last message. A step is covered by a live allowlist entry only when it is a command the
rules alone class as a server read, without a secret and without a known secret path: the database's rule admits it,
and no approval is asked. dispatch.py stays the only writer of tool_calls: this module writes through its helpers."""

import asyncio
import dataclasses
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.models import PROPOSAL_TOOLS, AgentMessage, AgentProfile, ToolCall
from app.approvals import inbox_live
from app.approvals.models import AllowlistEntry, Approval
from app.audit import Result, RiskClass, Source
from app.audit import record as record_event
from app.gateway import audit, dispatch, waiting
from app.gateway.classifier import Classification
from app.gateway.classifier.classify import stricter
from app.gateway.dispatch import Answer, CallContext, ToolRefused, ToolSpec
from app.gateway.executor_door import EXECUTOR_UNAVAILABLE, DoorRefusal, ExecutorDoor
from app.gateway.identity import Identity
from app.gateway.secret_check import check_secrets
from app.inventory.models import Server
from app.vault.usable import usable_secrets

MAX_PENDING = 5
TOO_MANY_PROPOSALS = "too_many_proposals"
MAX_COMMANDS = "max_commands"
SECRET_PATH = "secret_path"
FORBIDDEN = "forbidden"
CALLER_GONE = "caller_gone"
COMPLETED = "completed"
NOT_APPROVED = "not_approved"


@dataclass(frozen=True)
class Step:
    number: int  # 1-based, the approval's step
    kind: Literal["command", "file_write"]
    command: str  # the exact approval text: a file write's JSON text for file_write
    secret_names: tuple[str, ...]
    classification: Classification
    rules_class: RiskClass  # the class by the rules alone, without secrets: what the allowlist goes by
    flags: tuple[str, ...]  # (SECRET_PATH,) or ()
    editable: bool  # a person may edit its command before approving (run_command only)


@dataclass(frozen=True)
class Plan:
    group_id: UUID
    servers: tuple[Server, ...]  # in run order: lower(name), then ID
    steps: tuple[Step, ...]
    reason: str | None
    expected_effect: str | None
    undo: str | None
    timeout_seconds: int
    output_limit_bytes: int
    shape: Callable[[Any], dict[str, Any]]  # the tool's `run` answer from the steps' results


@dataclass
class Ran:
    """What ran: per step its number, its command (an edited one when a person edited it), who edited it, and per
    server its result, its error, or not_run; and where the run stopped, if it did."""

    steps: list[dict[str, Any]] = field(default_factory=list)
    failed_at: dict[str, Any] | None = None


class Blocked(Exception):
    """The plan may not be proposed: a forbidden step (with its rule), a secret that may not be used (with its name,
    when one is to blame, and its server), or a missing switch. The call is recorded blocked."""

    def __init__(
        self, reason: str, *, rule: str | None = None, secret: str | None = None, server: Server | None = None
    ):
        super().__init__(reason)
        self.reason = reason
        self.rule = rule
        self.secret = secret
        self.server = server


def risk_class_of(plan: Plan) -> RiskClass:
    """The strictest class of the plan's steps."""
    risk_class = plan.steps[0].classification.risk_class
    for step in plan.steps[1:]:
        risk_class = stricter(risk_class, step.classification.risk_class)
    return risk_class


def _secret_names(plan: Plan) -> list[str]:
    """Every secret the steps name, once each without case, in the order named."""
    names: dict[str, str] = {}
    for step in plan.steps:
        for name in step.secret_names:
            names.setdefault(name.lower(), name)
    return list(names.values())


async def check(db: AsyncSession, identity: Identity, plan: Plan) -> None:
    """Blocked when a named secret may not be used on a server; ToolRefused when the agent session has MAX_PENDING
    proposals waiting already, or its profile's max_commands proposals since the person's last message."""
    names = _secret_names(plan)
    refusal = await check_secrets(db, names, [server.id for server in plan.servers])
    if refusal is not None:
        server = next(server for server in plan.servers if server.id == refusal.server_id)
        raise Blocked(refusal.reason, secret=await _to_blame(db, server.id, names), server=server)
    pending = await db.scalar(
        select(func.count())
        .select_from(ToolCall)
        .where(ToolCall.session_id == identity.session_id, ToolCall.state == "pending")
    )
    if pending >= MAX_PENDING:
        raise ToolRefused(TOO_MANY_PROPOSALS)
    if await _commands_used_up(db, identity):
        raise ToolRefused(MAX_COMMANDS)


async def _commands_used_up(db: AsyncSession, identity: Identity) -> bool:
    """Whether the session has made its profile's max_commands proposals since the person's last message, whatever
    their state. No profile, or no limit, is no limit."""
    if identity.profile_id is None:
        return False
    limit = await db.scalar(select(AgentProfile.max_commands).where(AgentProfile.id == identity.profile_id))
    if limit is None:
        return False
    since = await db.scalar(
        select(func.max(AgentMessage.created_at)).where(
            AgentMessage.session_id == identity.session_id, AgentMessage.role == "user"
        )
    )
    query = (
        select(func.count())
        .select_from(ToolCall)
        .where(ToolCall.session_id == identity.session_id, ToolCall.tool.in_(PROPOSAL_TOOLS))
    )
    if since is not None:
        query = query.where(ToolCall.created_at >= since)
    return await db.scalar(query) >= limit


async def _to_blame(db: AsyncSession, server_id: UUID, names: Sequence[str]) -> str | None:
    """The first secret refused on its own on the server, or None when only names together are (two names that
    share an environment variable)."""
    for name in names:
        reason, _ = await usable_secrets(db, server_id, [name])
        if reason is not None:
            return name
    return None


async def allowlisted(db: AsyncSession, plan: Plan) -> dict[tuple[int, UUID], UUID]:
    """The live allowlist entry, by (step, server), of each step that may run on one: a command without a secret or a
    known secret path, which the rules alone class as a server read, entered with exactly its text."""
    found: dict[tuple[int, UUID], UUID] = {}
    server_ids = [server.id for server in plan.servers]
    for step in plan.steps:
        if (
            step.kind != "command"
            or step.secret_names
            or SECRET_PATH in step.flags
            or step.rules_class != RiskClass.SERVER_READ
        ):
            continue
        rows = await db.execute(
            select(AllowlistEntry.server_id, AllowlistEntry.id).where(
                AllowlistEntry.server_id.in_(server_ids),
                AllowlistEntry.removed_at.is_(None),
                AllowlistEntry.command.collate("C") == step.command,
            )
        )
        for server_id, entry_id in rows:
            found[(step.number, server_id)] = entry_id
    return found


def classification_json(classification: Classification) -> dict[str, Any]:
    """How a step's class was found, as an approval holds it: the probabilities as whole percents."""
    probabilities = classification.probabilities
    return {
        "rule": classification.rule,
        "model_asked": classification.model_asked,
        "model": classification.model,
        "steered": classification.steered,
        "silent": classification.silent,
        "probabilities": (
            None if probabilities is None else {name: round(value * 100) for name, value in probabilities.items()}
        ),
    }


def _what(step: Step) -> dict[str, Any]:
    """What a step does, for the event: its command, or a file write's path and edits or content."""
    if step.kind == "file_write":
        return json.loads(step.command)
    return {"command": step.command}


async def record(
    db: AsyncSession,
    identity: Identity,
    spec: ToolSpec,
    sent: dict[str, Any],
    plan: Plan,
    allowlisted: dict[tuple[int, UUID], UUID],
    source: Source,
) -> UUID:
    """Records, in one transaction, the pending tool call, one approval per step and server without an allowlist
    entry, and approval.requested when any approval was asked, and commits. Returns the tool call's ID. A record that
    fails rolls back and raises: nothing of the proposal remains."""
    risk_class = risk_class_of(plan)
    try:
        tool_call_id = await dispatch._tool_call(
            db, identity, spec.name, sent, risk_class, "pending", None, finished_at=None
        )
        steps = []
        for step in plan.steps:
            asked = [server for server in plan.servers if (step.number, server.id) not in allowlisted]
            covered = [server for server in plan.servers if (step.number, server.id) in allowlisted]
            db.add_all(
                Approval(
                    tool_call_id=tool_call_id,
                    step=step.number,
                    server_id=server.id,
                    server_name=server.name,
                    command=step.command,
                    secret_names=list(step.secret_names),
                    risk_class=step.classification.risk_class.value,
                    kind=step.kind,
                    classification=classification_json(step.classification),
                    flags=list(step.flags),
                    request_hash=b"",  # the database computes it
                )
                for server in asked
            )
            steps.append(
                {
                    "step": step.number,
                    "kind": step.kind,
                    **_what(step),
                    "servers": [server.name for server in asked],
                    "allowlisted": [server.name for server in covered],
                    "risk_class": step.classification.risk_class.value,
                    "rule": step.classification.rule,
                    "flags": list(step.flags),
                }
            )
        await db.flush()
        if any(step["servers"] for step in steps):
            event = audit.tool_call_event(
                audit.APPROVAL_REQUESTED,
                identity,
                tool_call_id,
                result=Result.SUCCESS,
                risk_class=risk_class,
                server=plan.servers[0] if len(plan.servers) == 1 else None,
                detail={
                    "tool": spec.name,
                    "steps": steps,
                    "secret_names": _secret_names(plan),
                    "reason": plan.reason,
                    "expected_effect": plan.expected_effect,
                    "undo": plan.undo,
                },
                source=source,
                group_id=plan.group_id,
            )
            # record_event() last: it holds the audit chain lock until the commit.
            await record_event(db, event)
        await db.commit()
    except dispatch.RECORD_ERRORS:
        await db.rollback()
        raise
    return tool_call_id


def blocked_outcome(spec_name: str, blocked: Blocked) -> dispatch._Outcome:
    """A plan that may not be proposed: the tool call is blocked, and the agent is told why and where."""
    named = {"rule": blocked.rule} if blocked.rule is not None else {}
    if blocked.secret is not None:
        named["secret"] = blocked.secret
    server = blocked.server
    return dispatch._Outcome(
        state="blocked",
        detail=blocked.reason,
        action=audit.TOOL_CALL_BLOCKED,
        event_detail={
            "tool": spec_name,
            "reason": blocked.reason,
            **named,
            "server_id": None if server is None else str(server.id),
        },
        server=server,
        answer=Answer(
            False,
            {
                "outcome": "blocked",
                "reason": blocked.reason,
                **named,
                "server": None if server is None else server.name,
            },
        ),
    )


async def record_outcome(
    db: AsyncSession,
    identity: Identity,
    spec_name: str,
    sent: dict[str, Any],
    risk_class: RiskClass,
    outcome: dispatch._Outcome,
    group_id: UUID | None,
    source: Source,
) -> UUID:
    """Records a call that ended before it was proposed (blocked or refused) with its event, and commits."""
    try:
        tool_call_id = await dispatch._write(db, identity, spec_name, sent, risk_class, outcome, group_id, source)
        await db.commit()
    except dispatch.RECORD_ERRORS:
        await db.rollback()
        raise
    return tool_call_id


async def propose(
    sessions: async_sessionmaker[AsyncSession],
    identity: Identity,
    spec: ToolSpec,
    sent: dict[str, Any],
    source: Source,
    context: CallContext,
) -> tuple[Answer, str]:
    """One call of a tool that proposes work: its answer, and its outcome for the log."""
    try:
        args = spec.arguments.model_validate(sent)
    except ValidationError as error:
        outcome = dispatch.invalid_outcome(spec, sent, error)
        return await _ended(sessions, identity, spec, sent, spec.risk_class, outcome, None, source)
    plan: Plan | None = None
    try:
        async with sessions() as db:
            plan = await spec.plan(db, identity, args, context.model)
            forbidden = next(
                (step for step in plan.steps if step.classification.risk_class == RiskClass.FORBIDDEN), None
            )
            if forbidden is not None:
                raise Blocked(FORBIDDEN, rule=forbidden.classification.rule)
            if not await context.door.ready():
                raise ToolRefused(EXECUTOR_UNAVAILABLE)
            await check(db, identity, plan)
            covered = await allowlisted(db, plan)
            tool_call_id = await record(db, identity, spec, sent, plan, covered, source)
    except (Blocked, ToolRefused) as stopped:
        if isinstance(stopped, Blocked):
            outcome = blocked_outcome(spec.name, stopped)
        else:
            outcome = dispatch.refused_outcome(spec.name, stopped)
        risk_class = spec.risk_class if plan is None else risk_class_of(plan)
        group_id = None if plan is None else plan.group_id
        return await _ended(sessions, identity, spec, sent, risk_class, outcome, group_id, source)

    asked = len(covered) < len(plan.steps) * len(plan.servers)
    decision: waiting.Decision = waiting.Approved(())
    if asked:
        await inbox_live.changed()
        decision = await waiting.wait(sessions, tool_call_id, context.caller_gone)
    if isinstance(decision, waiting.Approved):
        run = asyncio.create_task(
            _run(sessions, identity, spec, plan, tool_call_id, decision.rows, covered, context.door, source, asked)
        )
        return await asyncio.shield(run)
    outcome = _undecided_outcome(spec.name, plan, decision)
    await _finish(sessions, identity, spec, plan, tool_call_id, outcome, source)
    await inbox_live.changed()
    return dataclasses.replace(outcome.answer, tool_call_id=tool_call_id), outcome.detail or outcome.state


async def _ended(
    sessions: async_sessionmaker[AsyncSession],
    identity: Identity,
    spec: ToolSpec,
    sent: dict[str, Any],
    risk_class: RiskClass,
    outcome: dispatch._Outcome,
    group_id: UUID | None,
    source: Source,
) -> tuple[Answer, str]:
    async with sessions() as db:
        tool_call_id = await record_outcome(db, identity, spec.name, sent, risk_class, outcome, group_id, source)
    return dataclasses.replace(outcome.answer, tool_call_id=tool_call_id), outcome.detail or outcome.state


def _one_server(plan: Plan) -> Server | None:
    return plan.servers[0] if len(plan.servers) == 1 else None


def _undecided_outcome(spec_name: str, plan: Plan, decision: waiting.Decision) -> dispatch._Outcome:
    """A proposal that never ran: rejected with the person's reason and name, expired, or withdrawn because its
    caller went away."""
    if isinstance(decision, waiting.Gone):
        return dispatch._Outcome(
            state="failed",
            detail=CALLER_GONE,
            action=audit.TOOL_CALL_FAILED,
            event_detail={"tool": spec_name, "reason": CALLER_GONE},
            server=_one_server(plan),
            answer=Answer(False, {"error": CALLER_GONE}),
        )
    if isinstance(decision, waiting.Rejected):
        detail, reason, by = "rejected", decision.reason, decision.by_name
    else:
        detail, reason, by = "expired", "expired", None
    return dispatch._Outcome(
        state="rejected",
        detail=detail,
        action=audit.TOOL_CALL_REJECTED,
        event_detail={"tool": spec_name, "reason": detail},
        server=_one_server(plan),
        answer=Answer(False, {"outcome": "rejected", "reason": reason, "by": by}),
    )


async def _finish(
    sessions: async_sessionmaker[AsyncSession],
    identity: Identity,
    spec: ToolSpec,
    plan: Plan,
    tool_call_id: UUID,
    outcome: dispatch._Outcome,
    source: Source,
) -> None:
    """Ends the pending tool call with its outcome and event, in a transaction of its own."""
    async with sessions() as db:
        try:
            await dispatch.finish(
                db, identity, tool_call_id, spec.name, risk_class_of(plan), outcome, plan.group_id, source
            )
            await db.commit()
        except dispatch.RECORD_ERRORS:
            await db.rollback()
            raise


def _failed(answer: dict[str, Any]) -> bool:
    return bool(answer.get("error")) or bool(answer.get("timed_out")) or answer.get("exit_status") != 0


async def _run(
    sessions: async_sessionmaker[AsyncSession],
    identity: Identity,
    spec: ToolSpec,
    plan: Plan,
    tool_call_id: UUID,
    approved: Sequence[waiting.LiveApproval],
    covered: dict[tuple[int, UUID], UUID],
    door: ExecutorDoor,
    source: Source,
    asked: bool,
) -> tuple[Answer, str]:
    """Runs each step on each server in run order, each on its approval (an edited one's command) or its allowlist
    entry, until the first failure; the rest is not run. Then ends the tool call as run, saying where it stopped, and
    tells the inbox when approvals were `asked`: here, so that it is told even when the caller went away."""
    rows = {(row.step, row.server_id): row for row in approved}
    ran = Ran()
    executions: list[dict[str, Any]] = []
    for step in plan.steps:
        step_rows = [rows[(step.number, server.id)] for server in plan.servers if (step.number, server.id) in rows]
        results: list[dict[str, Any]] = []
        for server in plan.servers:
            if ran.failed_at is not None:
                results.append({"server": server.name, "not_run": True})
                continue
            row = rows.get((step.number, server.id))
            entry = covered.get((step.number, server.id))
            body: dict[str, Any] = {
                "server_id": str(server.id),
                "command": step.command if row is None else row.command,
                "secrets": list(step.secret_names),
                "kind": step.kind,
                "tool_call_id": str(tool_call_id),
                "tool": spec.name,
                "timeout_seconds": plan.timeout_seconds,
                "max_output_bytes": plan.output_limit_bytes,
            }
            if row is not None:
                body["approval_id"] = str(row.id)
            elif entry is not None:
                body["allowlist_id"] = str(entry)
            if row is None and entry is None:  # no approved row: its server was removed while the call waited
                answer: dict[str, Any] = {"error": NOT_APPROVED}
            else:
                sent = await door.execute(body, plan.timeout_seconds)
                answer = {"error": sent.reason} if isinstance(sent, DoorRefusal) else sent
            if answer.get("error"):
                results.append({"server": server.name, "error": answer["error"]})
            else:
                results.append(
                    {
                        "server": server.name,
                        "exit_status": answer.get("exit_status"),
                        "timed_out": answer.get("timed_out"),
                        "output": answer.get("output"),
                        "truncated": answer.get("truncated"),
                        "duration_ms": answer.get("duration_ms"),
                    }
                )
            executions.append(
                {
                    "step": step.number,
                    "server_id": str(server.id),
                    "execution_id": answer.get("execution_id"),
                    "exit_status": answer.get("exit_status"),
                    "error": answer.get("error"),
                    "allowlisted": row is None and entry is not None,
                }
            )
            if _failed(answer):
                ran.failed_at = {"step": step.number, "server": server.name}
        ran.steps.append(
            {
                "step": step.number,
                "command": step_rows[0].command if step_rows else step.command,
                "edited_by": step_rows[0].edited_by if step_rows else None,
                "results": results,
            }
        )
    failed_at = ran.failed_at
    detail = COMPLETED if failed_at is None else f"failed_at:{failed_at['step']}:{failed_at['server']}"
    outcome = dispatch._Outcome(
        state="run",
        detail=detail,
        action=audit.TOOL_CALL_RUN,
        event_detail={"tool": spec.name, "executions": executions, "failed_at": failed_at},
        server=_one_server(plan),
        answer=Answer(True, plan.shape(ran), tool_call_id),
    )
    await _finish(sessions, identity, spec, plan, tool_call_id, outcome, source)
    if asked:
        await inbox_live.changed()
    return outcome.answer, "run"
