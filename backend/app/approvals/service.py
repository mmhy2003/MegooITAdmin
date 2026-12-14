"""The decisions people take on proposals. A proposal is decided as a whole: every live row of its tool call at once.
Times are the database's, as the executor's trigger and the gateway read them."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import FORBIDDEN, deny
from app.access.permissions import Access
from app.agents.models import AgentSession, ToolCall
from app.approvals import actions, second_factor, views
from app.approvals.models import APPROVAL_FLAGS, APPROVAL_RISK_CLASSES, Approval, ProposalView
from app.approvals.policy import CODE_RULES, TWO_APPROVER_RULES, approval_rule  # the rules stay importable here
from app.audit import Event, Result, RiskClass, Target, changes, record, source_of
from app.auth.models import User
from app.auth.service import Refusal, actor_of
from app.gateway.classifier import classify
from app.gateway.classifier.paths import mentions_secret_path
from app.inventory.models import Server, ServerGroup

# An undecided proposal's time, and an approved row's time to start before its run's timeouts are added.
DECISION_TIME = timedelta(minutes=15)
DEFAULT_TIMEOUT_SECONDS = 60
(SECRET_PATH,) = APPROVAL_FLAGS


def run_grace(tool_call: ToolCall) -> timedelta:
    """How long the proposal's last execution may wait for the ones before it: the timeout of each execution but one.
    A run_command runs each step on each of its servers; the other tools run on one server."""
    arguments: dict[str, Any] = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
    timeout = arguments.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS
    servers = len(arguments.get("servers") or ()) if tool_call.tool == "run_command" else 1
    steps = len(arguments.get("steps") or ())
    return timedelta(seconds=timeout * (max(steps, 1) * max(servers, 1) - 1))


@dataclass
class _Proposal:
    """A proposal's tool call, its live rows (locked), the person whose agent session made it, and its servers' group:
    None when every server was removed."""

    call: ToolCall
    session_user_id: UUID
    rows: list[Approval]
    group: ServerGroup | None

    @property
    def context(self) -> dict[str, str]:
        context = {"tool_call_id": str(self.call.id), "agent_session_id": str(self.call.session_id)}
        if self.group is not None:
            context["server_group_id"] = str(self.group.id)
        return context


async def _locked(db: AsyncSession, access: Access, tool_call_id: UUID) -> _Proposal:
    """The proposal with its live rows locked FOR UPDATE. Who may read it, or sees its group, learns that it exists;
    anyone else gets 404, as for one that does not."""
    found = (
        await db.execute(
            select(ToolCall, AgentSession.user_id, views.readable(access))
            .join(AgentSession, AgentSession.id == ToolCall.session_id)
            .where(ToolCall.id == tool_call_id)
        )
    ).first()
    rows: list[Approval] = []
    if found is not None:
        query = select(Approval).where(Approval.tool_call_id == tool_call_id, views.LIVE).with_for_update()
        rows = list((await db.scalars(query.execution_options(populate_existing=True))).all())
    server_ids = [row.server_id for row in rows if row.server_id is not None]
    group = None
    if server_ids:
        group = await db.scalar(
            select(ServerGroup).join(Server, Server.server_group_id == ServerGroup.id).where(Server.id == server_ids[0])
        )
    if not rows or not (found[2] or (group is not None and access.sees(group.id))):
        raise HTTPException(404, "not_found")
    return _Proposal(call=found[0], session_user_id=found[1], rows=rows, group=group)


async def _decidable(db: AsyncSession, request: Request, user: User, access: Access, proposal: _Proposal) -> datetime:
    """Refuses a proposal the person may not approve or edit, or that no one can any more; the database's time."""
    if proposal.call.state != "pending":
        raise HTTPException(409, "withdrawn")
    group = proposal.group
    if not (access.is_owner or (group is not None and access.manages(group.id))):
        group_id = None if group is None else group.id
        await deny(request, user, required="admin", status=403, detail=FORBIDDEN, group_id=group_id)
    if group is None or any(row.server_id is None for row in proposal.rows):
        raise HTTPException(409, "server_removed")
    now = await db.scalar(select(func.now()))
    if any(row.expires_at <= now for row in proposal.rows):
        raise HTTPException(409, "expired")
    return now


def _strictest(rows: Sequence[Approval]) -> RiskClass:
    return RiskClass(max((row.risk_class for row in rows), key=APPROVAL_RISK_CLASSES.index))


async def approve(
    db: AsyncSession, request: Request, user: User, access: Access, tool_call_id: UUID, code: str | None
) -> Refusal | None:
    """One approval of the whole proposal by the person. It approves every row when one approver is enough, or when it
    is the second of two; the first of two is written on every row, which stays pending with 15 new minutes. A
    destructive row asks the group's rule for the whole proposal. Refused with HTTPException, or with a Refusal (a
    code that was wrong or not checked) whose event the caller commits."""
    proposal = await _locked(db, access, tool_call_id)
    call, rows, group = proposal.call, proposal.rows, proposal.group
    now = await _decidable(db, request, user, access, proposal)
    if any(row.state != "pending" for row in rows):
        raise HTTPException(409, "already_decided")
    own_session = proposal.session_user_id == user.id
    first_approver = rows[0].approver_id
    rule = approval_rule(
        risk_classes=[row.risk_class for row in rows],
        destructive_approval=group.destructive_approval,
        own_session_approvals=group.own_session_approvals,
        own_session=own_session,
        first_approver_id=first_approver,
        reader_id=user.id,
    )
    if rule.refusal == "own_session_not_allowed":
        raise HTTPException(403, rule.refusal)
    if rule.refusal == "second_approver_needed":
        # Before the code, so a refused second approval does not spend one.
        raise HTTPException(409, rule.refusal)

    needed, with_code = rule.needed, rule.with_code
    context = proposal.context
    if with_code:
        if code is None:
            raise HTTPException(422, "code_required")
        refusal = await second_factor.check(db, request, user, code, context)
        if refusal is not None:
            return refusal

    if first_approver is not None:
        position = "second"
    else:
        position = "only" if needed == 1 else "first"
    final = position != "first"
    expires_at = now + DECISION_TIME + (run_grace(call) if final else timedelta())
    for row in rows:
        if position == "second":
            row.second_approver_id, row.second_approved_at = user.id, now
        else:
            row.approver_id, row.approved_at = user.id, now
        if final:
            row.state, row.decided_at = "approved", now
            if with_code and row.risk_class == "destructive":
                row.second_factor_at = now
        row.expires_at = expires_at
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        Event(
            action=actions.APPROVAL_GRANTED,
            actor=actor_of(user),
            target=Target(type="proposal", id=str(call.id)),
            context=context,
            source=source_of(request, auth_method="password", mfa=True),
            result_detail={"position": position, "own_session": own_session, "code": with_code},
            risk_class=_strictest(rows),
        ),
    )
    return None


async def edit_command(
    db: AsyncSession, request: Request, user: User, access: Access, tool_call_id: UUID, step: int, command: str
) -> dict[str, str] | None:
    """The person changes a run_command step's command before approving. The new command is classed by the rules alone
    (the API never reaches the decision model) and replaces each server's row of the step with a new row, so it needs
    its own approval; a first approval is cleared on every row and every row gets 15 new minutes. A forbidden command
    is refused: its event is recorded and the refusal's detail returned, for the caller to commit and answer 422."""
    proposal = await _locked(db, access, tool_call_id)
    now = await _decidable(db, request, user, access, proposal)
    if proposal.call.tool != "run_command":
        raise HTTPException(409, "not_editable")
    replaced = [row for row in proposal.rows if row.step == step]
    if not replaced:
        raise HTTPException(404, "not_found")
    arguments: dict[str, Any] = proposal.call.arguments if isinstance(proposal.call.arguments, dict) else {}
    if len(replaced) < len(set(arguments.get("servers") or ())):
        # An allowlist entry covers the step on the servers without a row: they would still run the old command.
        raise HTTPException(409, "allowlisted")
    if any(row.state != "pending" for row in replaced):
        raise HTTPException(409, "already_decided")
    classification = await classify(command, replaced[0].secret_names, None)
    change = changes({"command": replaced[0].command}, {"command": command})
    if classification.risk_class == RiskClass.FORBIDDEN:
        refusal = {"reason": "forbidden", "rule": classification.rule}
        await record(db, _edited(request, user, proposal, change, {"step": step, **refusal}, RiskClass.FORBIDDEN))
        return refusal

    expires_at = now + DECISION_TIME
    flags = [SECRET_PATH] if mentions_secret_path(command) else []
    for row in proposal.rows:
        if row.step == step:
            row.state, row.decided_at = "replaced", now
            continue
        if row.state == "pending":
            row.approver_id = row.approved_at = None
        row.expires_at = expires_at
    await db.flush()
    added = [
        Approval(
            tool_call_id=row.tool_call_id,
            step=step,
            server_id=row.server_id,
            server_name=row.server_name,
            command=command,
            secret_names=list(row.secret_names),
            risk_class=classification.risk_class.value,
            kind="command",
            # The rules alone: no model was asked, so there is nothing of it to keep.
            classification={
                "rule": classification.rule,
                "model_asked": False,
                "model": None,
                "steered": False,
                "silent": None,
                "probabilities": None,
            },
            flags=flags,
            # The database fills it in.
            request_hash=b"",
            replaces_id=row.id,
            edited_by_id=user.id,
            expires_at=expires_at,
        )
        for row in replaced
    ]
    db.add_all(added)
    await db.flush()
    live = [row for row in proposal.rows if row.step != step] + added
    detail = {"step": step, "risk_class": classification.risk_class.value, "rule": classification.rule}
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _edited(request, user, proposal, change, detail, _strictest(live)))
    return None


def _edited(
    request: Request, user: User, proposal: _Proposal, change: Any, detail: dict[str, Any], risk_class: RiskClass
) -> Event:
    return Event(
        action=actions.APPROVAL_EDITED,
        actor=actor_of(user),
        result=Result.SUCCESS if risk_class != RiskClass.FORBIDDEN else Result.FAILURE,
        target=Target(type="proposal", id=str(proposal.call.id)),
        context=proposal.context,
        source=source_of(request, auth_method="password", mfa=True),
        change=change,
        result_detail=detail,
        risk_class=risk_class,
    )


async def reject(
    db: AsyncSession, request: Request, user: User, access: Access, tool_call_id: UUID, reason: str
) -> None:
    """The person rejects the whole proposal with a reason, which reaches the agent. The Owner, the group's Admins and
    the person whose agent session made it may reject."""
    proposal = await _locked(db, access, tool_call_id)
    if proposal.call.state != "pending":
        raise HTTPException(409, "withdrawn")
    group = proposal.group
    own_session = proposal.session_user_id == user.id
    if not (access.is_owner or own_session or (group is not None and access.manages(group.id))):
        group_id = None if group is None else group.id
        await deny(request, user, required="admin", status=403, detail=FORBIDDEN, group_id=group_id)
    pending = [row for row in proposal.rows if row.state == "pending"]
    if not pending:
        raise HTTPException(409, "already_decided")
    now = await db.scalar(select(func.now()))
    for row in pending:
        row.state, row.rejected_by_id, row.reason, row.decided_at = "rejected", user.id, reason, now
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        Event(
            action=actions.APPROVAL_REJECTED,
            actor=actor_of(user),
            target=Target(type="proposal", id=str(proposal.call.id)),
            context=proposal.context,
            source=source_of(request, auth_method="password", mfa=True),
            reason=reason,
            risk_class=_strictest(proposal.rows),
        ),
    )


async def viewed(db: AsyncSession, request: Request, user: User, access: Access, tool_call_id: UUID) -> None:
    """The person had the waiting proposal's approval card on screen. The first time only, and only while it waits
    and has not lapsed, it is recorded; anything else does nothing. 404 when the person may not read it."""
    found = (await db.execute(views._proposals(access).where(ToolCall.id == tool_call_id))).first()
    if found is None:
        raise HTTPException(404, "not_found")
    call, session_user_id = found
    loaded = await views._Loaded.of(db, access, [(call, session_user_id)])
    live = loaded.rows[call.id]
    now = await db.scalar(select(func.now()))
    if views.proposal_state(call, live) != "waiting" or any(row.expires_at <= now for row in live):
        return
    added = await db.scalar(
        insert(ProposalView)
        .values(tool_call_id=call.id, user_id=user.id)
        .on_conflict_do_nothing()
        .returning(ProposalView.tool_call_id)
    )
    if added is None:
        return
    group = loaded.group(call)
    own_session = session_user_id == user.id
    context = {"tool_call_id": str(call.id), "agent_session_id": str(call.session_id)}
    if group is not None:
        context["server_group_id"] = str(group[0])
    reader = views._reader(access, call, session_user_id, live, group)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        Event(
            action=actions.APPROVAL_VIEWED,
            actor=actor_of(user),
            target=Target(type="proposal", id=str(call.id)),
            context=context,
            source=source_of(request, auth_method="password", mfa=True),
            result_detail={"may_approve": reader.may_approve, "own_session": own_session},
            risk_class=_strictest(live),
        ),
    )
