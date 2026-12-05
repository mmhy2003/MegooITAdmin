"""An action on one process of a server: a signal (End, Kill, HUP, STOP, CONT) or a new priority.

The person names the process by its PID and start time, as their table showed it. The backend signs in to the server,
reads megoo-ctl's version, and the process and its ancestors' accounts as the server's account (target.sh), and
refuses a gone process, a PID that now belongs to another process and a protected one (app.processes.protection).
megoo-ctl 2 then checks the start time again as root before it signals or renices. Each action is one audit event, a refusal included; the event holds
the process's PID, start time, name and account, never its command line."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException, Request

from app.audit import Event, Result, Target, record, record_alone, source_of
from app.auth.models import User
from app.auth.service import actor_of
from app.core.db import DbSession
from app.inventory.connection import ConnectionRefused, open_connection
from app.inventory.models import Server, ServerGroup
from app.processes import audit, parse
from app.processes.protected import names_of
from app.processes.protection import protection_of
from app.processes.schemas import ActionOut, PriorityIn, SignalIn
from app.ssh import client
from app.ssh.client import CTL

TARGET_SCRIPT = Path(__file__).with_name("target.sh").read_bytes()
TARGET_TIMEOUT = 10.0  # seconds target.sh may take
TARGET_OUTPUT = 8192  # bytes of target.sh's output: one stat line, an account and up to 64 ancestors' accounts
CTL_TIMEOUT = 10.0  # seconds megoo-ctl may take
CTL_OUTPUT = 4096  # bytes of megoo-ctl's output, which nobody reads
CTL_VERSION = 2  # the first megoo-ctl that checks the start time
NEED_REASON = frozenset({"TERM", "KILL", "STOP"})  # the signals the group's "Require a reason" covers
# megoo-ctl's exit status: 0 sent, 3 gone or changed, 1 or 2 refused by sudo or megoo-ctl; anything else failed.
CTL_EXITS = {0: "sent", 3: "process_gone", 1: "denied", 2: "denied"}


class Refused(Exception):
    """The action was not sent: `reason` is the 409's detail and the event's result; `protection` is the rule of a
    protected process."""

    def __init__(self, reason: str, protection: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.protection = protection


@dataclass(frozen=True)
class _Action:
    event: str  # the audit action
    key: str  # "signal" or "priority": the detail's key of the value
    value: str | int
    call: list[str]  # megoo-ctl's call and its first argument, before the PID and the start time


def _action_of(body: SignalIn | PriorityIn) -> _Action:
    if isinstance(body, SignalIn):
        return _Action(audit.PROCESSES_SIGNAL_SENT, "signal", body.signal, ["signal", body.signal])
    return _Action(audit.PROCESSES_PRIORITY_CHANGED, "priority", body.priority, ["priority", str(body.priority)])


async def act(
    db: DbSession, request: Request, user: User, server_id: UUID, pid: int, body: SignalIn | PriorityIn
) -> ActionOut:
    """Sends the action to the process (pid, body.start) of the server, which the route's guard saw. A refusal is a
    failure event, recorded alone, and a 409 whose detail is its reason: reason_required, the SSH reasons,
    ctl_out_of_date, process_gone, pid_reused, protected, denied or failed."""
    server = await db.get(Server, server_id)
    group = await db.get(ServerGroup, server.server_group_id)
    action = _action_of(body)
    actor = actor_of(user)
    source = source_of(request, auth_method="password", mfa=True)
    detail: dict = {"pid": pid, "start": body.start, "name": None, "user": None, action.key: action.value}

    def event(result: Result, outcome: str, **extra: str) -> Event:
        return Event(
            action=action.event,
            actor=actor,
            result=result,
            target=Target(type="server", id=str(server.id), name=server.name),
            context={"server_group_id": str(group.id)},
            source=source,
            reason=body.reason,
            result_detail={**detail, "result": outcome, **extra},
        )

    try:
        if group.session_require_reason and action.value in NEED_REASON and body.reason is None:
            raise Refused("reason_required")
        try:
            async with open_connection(server, actor=actor, source=source) as conn:
                if ((await client.setup_of(conn)).version or 0) < CTL_VERSION:
                    raise Refused("ctl_out_of_date")
                target = await _target(conn, pid)
                detail.update(name=target.name, user=target.user)
                if target.start != body.start:
                    raise Refused("pid_reused")
                names = (await names_of(db, [group.id])).get(group.id, frozenset())
                protection = protection_of(
                    pid=pid,
                    name=target.name,
                    user=target.user,
                    kernel=parse.kernel_of(pid, target.ppid),
                    platform_user=server.connection_settings["username"],
                    names=names,
                    ancestors=target.ancestors,
                )
                if protection is not None:
                    raise Refused("protected", protection)
                argv = ["sudo", "-n", CTL, *action.call, str(pid), str(body.start)]
                sent = await client.run_command(conn, argv, timeout=CTL_TIMEOUT, max_output=CTL_OUTPUT)
        except ConnectionRefused as refused:
            raise Refused(refused.detail) from refused
        except client.SshFailure as failure:
            raise Refused(failure.reason) from failure
        outcome = CTL_EXITS.get(sent.exit_status, "failed")
        if outcome != "sent":
            raise Refused(outcome)
    except Refused as refused:
        extra = {} if refused.protection is None else {"protection": refused.protection}
        await record_alone(event(Result.FAILURE, refused.reason, **extra))
        raise HTTPException(409, refused.reason) from refused
    await record(db, event(Result.SUCCESS, "sent"))
    return ActionOut(name=detail["name"], pid=pid, at=datetime.now(UTC))


async def _target(conn: client.Connection, pid: int) -> parse.Target:
    """The process as the server's account reads it. Gone, or an answer that does not parse: process_gone."""
    result = await client.run_script(conn, TARGET_SCRIPT, [str(pid)], timeout=TARGET_TIMEOUT, max_output=TARGET_OUTPUT)
    target = None if result.exit_status != 0 else parse.parse_target(result.output)
    if target is None or target.pid != pid:
        raise Refused("process_gone")
    return target
