"""How people read proposals. A proposal is a tool call with at least one approval; its group is its approvals'
servers' group, which every row shares. Only live rows count (an edited command's replaced rows are its history). The
Owner and Auditors read every proposal; anyone else reads those of the groups they are an Admin of, and those their
own agent sessions made."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, case, exists, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access, GroupRole
from app.agents.models import AgentSession, ToolCall
from app.approvals.models import Approval, Execution
from app.approvals.policy import ApprovalRule, approval_rule
from app.approvals.schemas import (
    ExecutionOut,
    FileWriteOut,
    PastCommand,
    ProposalOut,
    ProposalPage,
    ProposalState,
    ProposalSummary,
    ReaderOut,
    SecretRef,
    ServerApprovalOut,
    StepOut,
)
from app.auth.models import User
from app.inventory.models import Server, ServerGroup
from app.vault.models import Secret

PAGE = 50
PAGE_MAX = 100
# A tool call that ended before a decision: its caller went away, or the gateway restarted.
WITHDRAWN = ("caller_gone", "interrupted")
LIVE = Approval.state != "replaced"
# A server's group: its ID, name, destructive_approval and own_session_approvals.
_Group = tuple[UUID, str, str, bool]


def _has_approval(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    return exists(select(Approval.id).where(Approval.tool_call_id == ToolCall.id, *conditions))


def _in_groups(group_ids: Iterable[UUID]) -> ColumnElement[bool]:
    servers = select(Server.id).where(Server.server_group_id.in_(list(group_ids)))
    return _has_approval(Approval.server_id.in_(servers))


def readable(access: Access) -> ColumnElement[bool]:
    """The tool calls the person may read as proposals: all for the Owner and Auditors; else those whose servers are
    in a group the person is an Admin of, and those of the person's own agent sessions."""
    if access.platform_role is not None:
        return true()
    managed = [group_id for group_id, grant in access.groups.items() if grant.role == GroupRole.ADMIN]
    own = ToolCall.session_id.in_(select(AgentSession.id).where(AgentSession.user_id == access.user_id))
    return or_(own, _in_groups(managed))


# proposal_state() as SQL, for the list's filter. The two must stay in step.
STATE = case(
    (ToolCall.state == "run", "run"),
    (
        or_(
            and_(ToolCall.state == "rejected", ToolCall.detail == "expired"),
            _has_approval(Approval.state == "expired"),
        ),
        "expired",
    ),
    (_has_approval(Approval.state == "rejected"), "rejected"),
    (and_(ToolCall.state == "failed", ToolCall.detail.in_(WITHDRAWN)), "withdrawn"),
    (and_(ToolCall.state == "pending", ~_has_approval(LIVE, Approval.state != "approved")), "approved"),
    else_="waiting",
)


def proposal_state(tool_call: ToolCall, rows: Sequence[Approval]) -> ProposalState:
    """The proposal's state from its tool call and its live rows."""
    states = {row.state for row in rows}
    if tool_call.state == "run":
        return "run"
    if (tool_call.state, tool_call.detail) == ("rejected", "expired") or "expired" in states:
        return "expired"
    if "rejected" in states:
        return "rejected"
    if tool_call.state == "failed" and tool_call.detail in WITHDRAWN:
        return "withdrawn"
    if tool_call.state == "pending" and states == {"approved"}:
        return "approved"
    return "waiting"


def _proposals(access: Access):
    return (
        select(ToolCall, AgentSession.user_id)
        .join(AgentSession, AgentSession.id == ToolCall.session_id)
        .where(_has_approval(), readable(access))
    )


async def list_proposals(
    db: AsyncSession,
    access: Access,
    state: ProposalState | None,
    server_group_id: UUID | None,
    agent_session_id: UUID | None,
    limit: int,
    before: datetime | None,
    *,
    waiting: bool | None = None,
) -> ProposalPage:
    """The proposals the person may read, newest first, created before `before` when given. `waiting` keeps only the
    waiting ones when true, and only the others when false."""
    query = _proposals(access)
    if state is not None:
        query = query.where(STATE == state)
    if waiting is not None:
        query = query.where(STATE == "waiting" if waiting else STATE != "waiting")
    if server_group_id is not None:
        query = query.where(_in_groups([server_group_id]))
    if agent_session_id is not None:
        query = query.where(ToolCall.session_id == agent_session_id)
    if before is not None:
        query = query.where(ToolCall.created_at < before)
    query = query.order_by(ToolCall.created_at.desc(), ToolCall.id.desc()).limit(limit)
    found = [(call, session_user_id) for call, session_user_id in await db.execute(query)]
    loaded = await _Loaded.of(db, access, found)
    items = [loaded.summary(call) for call, _ in found]
    return ProposalPage(items=items, next_before=found[-1][0].created_at if len(found) == limit else None)


async def read_proposal(db: AsyncSession, access: Access, proposal_id: UUID) -> ProposalOut | None:
    """One proposal with its steps, or None when it does not exist or the person may not read it."""
    found = (await db.execute(_proposals(access).where(ToolCall.id == proposal_id))).first()
    if found is None:
        return None
    call, session_user_id = found
    loaded = await _Loaded.of(db, access, [(call, session_user_id)])
    arguments = call.arguments if isinstance(call.arguments, dict) else {}
    return ProposalOut(
        **loaded.summary(call).model_dump(),
        steps=loaded.steps(call),
        reason=_text(arguments.get("reason")),
        expected_effect=_text(arguments.get("expected_effect")),
        undo=_text(arguments.get("undo")),
        agent_session_id=call.session_id,
        own_session=session_user_id == access.user_id,
    )


@dataclass(frozen=True)
class InboxState:
    """The person's waiting proposals that have not lapsed."""

    count: int  # those the person may approve now
    stamp: str  # differs whenever the person's waiting, not lapsed proposals differ
    next_expiry: datetime | None  # the earliest expires_at among them


async def inbox_state(db: AsyncSession, access: Access) -> InboxState:
    """The sidebar number and the stamp of the person's inbox. A lapsed proposal (a live row past its expiry that
    the sweeper has not marked yet) is left out, as it can no longer be approved."""
    now = await db.scalar(select(func.now()))
    query = _proposals(access).where(ToolCall.state == "pending", STATE == "waiting")
    found = [(call, session_user_id) for call, session_user_id in await db.execute(query)]
    loaded = await _Loaded.of(db, access, found)
    count, entries, expiries = 0, [], []
    for call, session_user_id in found:
        live = loaded.rows[call.id]
        if any(row.expires_at <= now for row in live):
            continue
        may_approve = _reader(access, call, session_user_id, live, loaded.group(call)).may_approve
        count += may_approve
        rows = sorted([str(row.id), row.state, str(row.approver_id)] for row in live)
        entries.append([str(call.id), rows, may_approve])
        expiries.extend(row.expires_at for row in live)
    stamp = hashlib.sha256(json.dumps(sorted(entries)).encode()).hexdigest()[:32]
    return InboxState(count=count, stamp=stamp, next_expiry=min(expiries, default=None))


def _reader(
    access: Access, call: ToolCall, session_user_id: UUID, live: Sequence[Approval], group: _Group | None
) -> ReaderOut:
    """What the reader may do with the proposal now. The same rule as service.approve; expiry is not looked at (the
    card reads expires_at)."""
    own = session_user_id == access.user_id
    waiting = call.state == "pending" and bool(live) and all(row.state == "pending" for row in live)
    removed = group is None or any(row.server_id is None for row in live)
    approver = access.is_owner or (group is not None and access.manages(group[0]))
    first_approver = live[0].approver_id if live else None
    if group is None:
        rule = ApprovalRule(1, False, 0 if first_approver is None else 1, None)
    else:
        rule = approval_rule(
            risk_classes=[row.risk_class for row in live],
            destructive_approval=group[2],
            own_session_approvals=group[3],
            own_session=own,
            first_approver_id=first_approver,
            reader_id=access.user_id,
        )
    blocked_by = None
    if waiting:
        blocked_by = "server_removed" if removed else "not_an_approver" if not approver else rule.refusal
    return ReaderOut(
        may_approve=waiting and blocked_by is None,
        may_edit=waiting and not removed and approver and call.tool == "run_command",
        may_reject=call.state == "pending"
        and any(row.state == "pending" for row in live)
        and (access.is_owner or own or approver),
        blocked_by=blocked_by,
        approvals_needed=rule.needed,
        approvals_given=rule.given,
        code_needed=rule.with_code,
    )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _run_order(row: Approval) -> tuple[int, str, str]:
    return row.step, row.server_name.lower(), str(row.server_id)


class _Loaded:
    """The rows of some tool calls, with the names, groups and executions they point to, read in a few queries, for
    one reader."""

    def __init__(self, access: Access) -> None:
        self.access = access
        self.session_users: dict[UUID, UUID] = {}  # tool call ID -> its agent session's user ID
        self.rows: dict[UUID, list[Approval]] = defaultdict(list)
        self.by_id: dict[UUID, Approval] = {}
        self.names: dict[UUID, str] = {}
        self.groups: dict[UUID, _Group] = {}  # server ID -> its group
        self.env_vars: dict[str, str | None] = {}  # a live row's secret name, lower-cased -> its secret's env_var
        self.executions: dict[UUID, Execution] = {}

    @classmethod
    async def of(cls, db: AsyncSession, access: Access, found: Sequence[tuple[ToolCall, UUID]]) -> "_Loaded":
        """`found` holds each tool call with its agent session's user ID."""
        loaded = cls(access)
        if not found:
            return loaded
        calls = [call for call, _ in found]
        loaded.session_users = {call.id: session_user_id for call, session_user_id in found}
        rows = await db.scalars(select(Approval).where(Approval.tool_call_id.in_([call.id for call in calls])))
        for row in rows:
            loaded.by_id[row.id] = row
            if row.state != "replaced":
                loaded.rows[row.tool_call_id].append(row)
        for live in loaded.rows.values():
            live.sort(key=_run_order)
        everyone = loaded.by_id.values()
        people = {
            person
            for row in everyone
            for person in (row.approver_id, row.second_approver_id, row.rejected_by_id, row.edited_by_id)
            if person is not None
        } | set(loaded.session_users.values())
        if people:
            found_names = await db.execute(select(User.id, User.name).where(User.id.in_(people)))
            loaded.names = {user_id: name for user_id, name in found_names}
        servers = {row.server_id for row in everyone if row.server_id is not None}
        if servers:
            found = await db.execute(
                select(
                    Server.id,
                    ServerGroup.id,
                    ServerGroup.name,
                    ServerGroup.destructive_approval,
                    ServerGroup.own_session_approvals,
                )
                .join(ServerGroup, ServerGroup.id == Server.server_group_id)
                .where(Server.id.in_(servers))
            )
            loaded.groups = {server_id: (group_id, name, rule, own) for server_id, group_id, name, rule, own in found}
        secret_names = {name.lower() for live in loaded.rows.values() for row in live for name in row.secret_names}
        if secret_names:
            found_secrets = await db.execute(
                select(Secret.name, Secret.env_var).where(func.lower(Secret.name).in_(secret_names))
            )
            loaded.env_vars = {name.lower(): env_var for name, env_var in found_secrets}
        live_ids = [row.id for live in loaded.rows.values() for row in live]
        found_executions = await db.scalars(select(Execution).where(Execution.approval_id.in_(live_ids)))
        loaded.executions = {execution.approval_id: execution for execution in found_executions}
        return loaded

    def _name(self, user_id: UUID | None) -> str | None:
        return None if user_id is None else self.names.get(user_id)

    def group(self, call: ToolCall) -> _Group | None:
        """The group of the call's live rows' servers; None once every one of them was removed."""
        return next((self.groups[row.server_id] for row in self.rows[call.id] if row.server_id in self.groups), None)

    def summary(self, call: ToolCall) -> ProposalSummary:
        live = self.rows[call.id]
        group = self.group(call)
        servers = list(dict.fromkeys(row.server_name for row in sorted(live, key=lambda row: _run_order(row)[1:])))
        approvers = [self._name(person) for row in live for person in (row.approver_id, row.second_approver_id)]
        session_user_id = self.session_users[call.id]
        return ProposalSummary(
            id=call.id,
            tool=call.tool,
            risk_class=call.risk_class,
            server_group_id=None if group is None else group[0],
            server_group_name=None if group is None else group[1],
            servers=servers,
            step_count=len({row.step for row in live}),
            state=proposal_state(call, live),
            created_at=call.created_at,
            approvers=list(dict.fromkeys(name for name in approvers if name is not None)),
            reader=_reader(self.access, call, session_user_id, live, group),
            expires_at=min((row.expires_at for row in live), default=None),
            session_person=self._name(session_user_id),
        )

    def steps(self, call: ToolCall) -> list[StepOut]:
        by_step: dict[int, list[Approval]] = defaultdict(list)
        for row in self.rows[call.id]:
            by_step[row.step].append(row)
        out = []
        for number, rows in sorted(by_step.items()):
            first = rows[0]
            pending = call.state == "pending" and all(row.state == "pending" for row in rows)
            editable = call.tool == "run_command" and pending
            secrets = [SecretRef(name=name, env_var=self.env_vars.get(name.lower())) for name in first.secret_names]
            out.append(
                StepOut(
                    number=number,
                    kind=first.kind,
                    command=first.command if first.kind == "command" else None,
                    file_write=_file_write(first.command) if first.kind == "file_write" else None,
                    risk_class=first.risk_class,
                    classification=first.classification,
                    flags=list(first.flags),
                    secret_names=list(first.secret_names),
                    secrets=secrets,
                    editable=editable,
                    servers=[self._server(row) for row in rows],
                )
            )
        return out

    def _server(self, row: Approval) -> ServerApprovalOut:
        execution = self.executions.get(row.id)
        return ServerApprovalOut(
            approval_id=row.id,
            server_id=row.server_id,
            server_name=row.server_name,
            state=row.state,
            approver=self._name(row.approver_id),
            second_approver=self._name(row.second_approver_id),
            rejected_by=self._name(row.rejected_by_id),
            reason=row.reason,
            edited_by=self._name(row.edited_by_id),
            expires_at=row.expires_at,
            history=self._history(row),
            execution=None if execution is None else ExecutionOut.model_validate(execution, from_attributes=True),
        )

    def _history(self, row: Approval) -> list[PastCommand]:
        """The rows the live row replaced, newest first."""
        history = []
        while row.replaces_id is not None and row.replaces_id in self.by_id:
            row = self.by_id[row.replaces_id]
            history.append(
                PastCommand(
                    approval_id=row.id,
                    command=row.command,
                    edited_by=self._name(row.edited_by_id),
                    created_at=row.created_at,
                )
            )
        return history


def _file_write(text: str) -> FileWriteOut:
    """A file write's JSON text (executor/files.py's canonical form) as its path and edits, or its content."""
    obj = json.loads(text)
    return FileWriteOut(path=obj["path"], as_root=obj["as_root"], edits=obj.get("edits"), content=obj.get("content"))
