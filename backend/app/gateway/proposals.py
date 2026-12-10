"""One proposal, before it waits: a tool's plan is checked, the allowlist is read, and the tool call is recorded with
one approval per step and server and the event approval.requested, in one transaction.

A plan names servers of one group and ordered steps, each with its class. The secrets every step names must be usable
on every server; an agent session has at most MAX_PENDING proposals waiting. A step is covered by a live allowlist
entry only when it is a command the rules alone class as a server read, without a secret and without a known secret
path: the database's rule admits it, and no approval is asked. dispatch.py stays the only writer of tool_calls: this
module writes through its helpers."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import ToolCall
from app.approvals.models import AllowlistEntry, Approval
from app.audit import Result, RiskClass, Source
from app.audit import record as record_event
from app.gateway import audit, dispatch
from app.gateway.classifier import Classification
from app.gateway.classifier.classify import stricter
from app.gateway.dispatch import Answer, ToolRefused, ToolSpec
from app.gateway.identity import Identity
from app.gateway.secret_check import check_secrets
from app.inventory.models import Server
from app.vault.usable import usable_secrets

MAX_PENDING = 5
TOO_MANY_PROPOSALS = "too_many_proposals"
SECRET_PATH = "secret_path"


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
    proposals waiting already."""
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
