"""An action on a unit or a container of a server: start, stop, restart, reload, enable or disable a systemd unit;
start, stop or restart a container.

The backend signs in to the server, reads megoo-ctl's version, then one sample of the process table as the server's
account (app.processes.members), and refuses the action when the sample cannot be read whole or a member of the unit
or the container is protected: the action would end or restart it. megoo-ctl then runs `systemctl <verb> <unit>` or
`docker <verb> <id>` as root. Each action is one audit event, a refusal included; the event holds the unit, or the
container's id and stored name, the verb and a protected member's name, PID and rule, never a command line."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.audit import Event, Result, Target, record, record_alone, source_of
from app.auth.models import User
from app.auth.service import actor_of
from app.core.db import DbSession
from app.checks.models import Container
from app.inventory.connection import ConnectionRefused, open_connection
from app.inventory.models import Server, ServerGroup
from app.processes import audit, members, parse
from app.processes.members import Protected
from app.processes.protected import names_of
from app.processes.schemas import ContainerActionIn, UnitActionIn, WorkloadActionOut
from app.ssh import client
from app.ssh.client import CTL

CTL_TIMEOUT = 60.0  # seconds megoo-ctl may take: a unit or a container may take long to stop
CTL_OUTPUT = 4096  # bytes of megoo-ctl's output, which nobody reads
UNIT_NEED_REASON = frozenset({"stop", "disable"})  # the unit verbs the group's "Require a reason" covers
CONTAINER_NEED_REASON = frozenset({"stop"})  # the container verbs it covers
UNIT_NOT_FOUND = 5  # systemctl's exit status for an unknown unit


class ActionRefused(Exception):
    """The action was not sent: `reason` is the 409's detail and the event's result; `member` is the protected member
    that refused it; `exit_status` is megoo-ctl's when it failed."""

    def __init__(self, reason: str, *, member: Protected | None = None, exit_status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.member = member
        self.exit_status = exit_status


async def refused_response(request: Request, refused: ActionRefused) -> JSONResponse:
    """409 with the reason as its detail, and the protected member when there is one. Registered in create_app: the
    refusal's event is already recorded alone, and the route's transaction rolls back."""
    body: dict = {"detail": refused.reason}
    if refused.member is not None:
        body["member"] = asdict(refused.member)
    return JSONResponse(body, status_code=409)


@dataclass(frozen=True)
class _Workload:
    event: str  # the audit action
    name: str  # the answer's name
    detail: dict  # the event's detail before the verb: {"unit": ...} or {"container_id": ..., "name": ...}
    members: Callable[[parse.Sample], list[parse.Raw]]
    call: list[str]  # megoo-ctl's call after CTL: ["systemctl", verb, unit] or ["docker", verb, id]
    need_reason: bool  # whether the group's "Require a reason" covers the verb
    not_found: int | None  # megoo-ctl's exit status for an unknown unit or container


async def act_on_unit(
    db: DbSession, request: Request, user: User, server_id: UUID, unit: str, body: UnitActionIn
) -> WorkloadActionOut:
    """Sends the verb to the unit of the server, which the route's guard saw."""
    server = await db.get(Server, server_id)
    group = await db.get(ServerGroup, server.server_group_id)
    workload = _Workload(
        event=audit.UNITS_ACTION_SENT,
        name=unit,
        detail={"unit": unit},
        members=lambda sample: members.of_unit(sample, unit),
        call=["systemctl", body.verb, unit],
        need_reason=body.verb in UNIT_NEED_REASON,
        not_found=UNIT_NOT_FOUND,
    )
    return await _act(db, request, user, server, group, workload, body.verb, body.reason)


async def act_on_container(
    db: DbSession, request: Request, user: User, server_id: UUID, container_id: str, body: ContainerActionIn
) -> WorkloadActionOut:
    """Sends the verb to the container of the server, which the route's guard saw. Its name is the stored one, when the
    collector has seen the container; the answer then shows the id's first 12 characters, as docker does."""
    server = await db.get(Server, server_id)
    group = await db.get(ServerGroup, server.server_group_id)
    name = await db.scalar(
        select(Container.name).where(Container.server_id == server_id, Container.container_id == container_id)
    )
    workload = _Workload(
        event=audit.CONTAINERS_ACTION_SENT,
        name=name or container_id[:12],
        detail={"container_id": container_id, "name": name},
        members=lambda sample: members.of_container(sample, container_id),
        call=["docker", body.verb, container_id],
        need_reason=body.verb in CONTAINER_NEED_REASON,
        not_found=None,
    )
    return await _act(db, request, user, server, group, workload, body.verb, body.reason)


async def _act(
    db: DbSession,
    request: Request,
    user: User,
    server: Server,
    group: ServerGroup,
    workload: _Workload,
    verb: str,
    reason: str | None,
) -> WorkloadActionOut:
    """A refusal is a failure event, recorded alone, and ActionRefused (a 409 whose detail is its reason):
    reason_required, the SSH reasons, denied, members_unreadable, protected, unit_not_found or failed."""
    actor = actor_of(user)
    source = source_of(request, auth_method="password", mfa=True)

    def event(result: Result, outcome: str, **extra: object) -> Event:
        return Event(
            action=workload.event,
            actor=actor,
            result=result,
            target=Target(type="server", id=str(server.id), name=server.name),
            context={"server_group_id": str(group.id)},
            source=source,
            reason=reason,
            result_detail={**workload.detail, "verb": verb, "result": outcome, **extra},
        )

    try:
        if group.session_require_reason and workload.need_reason and reason is None:
            raise ActionRefused("reason_required")
        try:
            async with open_connection(server, actor=actor, source=source) as conn:
                if (await client.setup_of(conn)).version is None:
                    raise ActionRefused("denied")
                sample = await members.read_sample(conn)
                if sample is None or sample.header.hidden or sample.truncated:
                    raise ActionRefused("members_unreadable")
                names = (await names_of(db, [group.id])).get(group.id, frozenset())
                member = members.first_protected(
                    sample,
                    workload.members(sample),
                    platform_user=server.connection_settings["username"],
                    names=names,
                )
                if member is not None:
                    raise ActionRefused("protected", member=member)
                argv = ["sudo", "-n", CTL, *workload.call]
                sent = await client.run_command(conn, argv, timeout=CTL_TIMEOUT, max_output=CTL_OUTPUT)
        except ConnectionRefused as refused:
            raise ActionRefused(refused.detail) from refused
        except client.SshFailure as failure:
            raise ActionRefused(failure.reason) from failure
        if workload.not_found is not None and sent.exit_status == workload.not_found:
            raise ActionRefused("unit_not_found")
        if sent.exit_status != 0:
            raise ActionRefused("failed", exit_status=sent.exit_status)
    except ActionRefused as refused:
        extra: dict[str, object] = {}
        if refused.exit_status is not None:
            extra["exit_status"] = refused.exit_status
        if refused.member is not None:
            extra["member"] = asdict(refused.member)
        await record_alone(event(Result.FAILURE, refused.reason, **extra))
        raise
    await record(db, event(Result.SUCCESS, "sent"))
    return WorkloadActionOut(name=workload.name, verb=verb, at=datetime.now(UTC))
