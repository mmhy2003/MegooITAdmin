"""The decisions people take on proposals. A proposal is decided as a whole: every live row of its tool call at once.
Times are the database's, as the executor's trigger and the gateway read them."""

from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import FORBIDDEN, deny
from app.access.permissions import Access
from app.agents.models import AgentSession, ToolCall
from app.approvals import actions, second_factor, views
from app.approvals.models import APPROVAL_RISK_CLASSES, Approval
from app.audit import Event, RiskClass, Target, record, source_of
from app.auth.models import User
from app.auth.service import Refusal, actor_of
from app.inventory.models import Server, ServerGroup

# An undecided proposal's time, and an approved row's time to start before its run's timeouts are added.
DECISION_TIME = timedelta(minutes=15)
DEFAULT_TIMEOUT_SECONDS = 60
CODE_RULES = ("one_with_code", "two_approvers_with_codes")
TWO_APPROVER_RULES = ("two_approvers", "two_approvers_with_codes")


def run_grace(tool_call: ToolCall) -> timedelta:
    """How long the proposal's last execution may wait for the ones before it: the timeout of each execution but one.
    A run_command runs each step on each of its servers; the other tools run on one server."""
    arguments: dict[str, Any] = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
    timeout = arguments.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS
    servers = len(arguments.get("servers") or ()) if tool_call.tool == "run_command" else 1
    steps = len(arguments.get("steps") or ())
    return timedelta(seconds=timeout * (max(steps, 1) * max(servers, 1) - 1))


async def approve(
    db: AsyncSession, request: Request, user: User, access: Access, tool_call_id: UUID, code: str | None
) -> Refusal | None:
    """One approval of the whole proposal by the person. It approves every row when one approver is enough, or when it
    is the second of two; the first of two is written on every row, which stays pending with 15 new minutes. A
    destructive row asks the group's rule for the whole proposal. Refused with HTTPException, or with a Refusal (a
    code that was wrong or not checked) whose event the caller commits."""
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
    # Who may read it, or sees its group, learns that it exists; anyone else gets 404, as for one that does not.
    if not rows or not (found[2] or (group is not None and access.sees(group.id))):
        raise HTTPException(404, "not_found")
    call, session_user_id, _ = found
    if call.state != "pending":
        raise HTTPException(409, "withdrawn")
    if not (access.is_owner or (group is not None and access.manages(group.id))):
        group_id = None if group is None else group.id
        await deny(request, user, required="admin", status=403, detail=FORBIDDEN, group_id=group_id)
    if group is None or len(server_ids) < len(rows):
        raise HTTPException(409, "server_removed")
    now = await db.scalar(select(func.now()))
    if any(row.expires_at <= now for row in rows):
        raise HTTPException(409, "expired")
    if any(row.state != "pending" for row in rows):
        raise HTTPException(409, "already_decided")
    own_session = session_user_id == user.id
    if own_session and not group.own_session_approvals:
        raise HTTPException(403, "own_session_not_allowed")

    destructive = any(row.risk_class == "destructive" for row in rows)
    needed = 2 if destructive and group.destructive_approval in TWO_APPROVER_RULES else 1
    first_approver = rows[0].approver_id
    if first_approver == user.id:
        # Before the code, so a refused second approval does not spend one.
        raise HTTPException(409, "second_approver_needed")
    context = {
        "tool_call_id": str(call.id),
        "agent_session_id": str(call.session_id),
        "server_group_id": str(group.id),
    }
    with_code = destructive and group.destructive_approval in CODE_RULES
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
            risk_class=RiskClass(max((row.risk_class for row in rows), key=APPROVAL_RISK_CLASSES.index)),
        ),
    )
    return None
