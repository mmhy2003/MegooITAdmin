"""list_servers and get_server: the inventory an agent reads for its person. A server is named by its name, in any
case, or its ID. An answer never holds a server's address, port, connection settings or host key."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.gateway.dispatch import ToolRefused, ToolResult, ToolSpec
from app.gateway.identity import Identity, blocked_in, open_groups
from app.inventory.models import Server, ServerGroup, ServerStatus, ServerTag
from app.inventory.servers import host_key_state, tags_of
from app.metrics.overview import iso
from app.metrics.store import read_overview

MAX_SERVERS = 200
SERVER_NOT_FOUND = "server_not_found"

ServerRef = Annotated[str, StringConstraints(min_length=1, max_length=255)]


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListServersArgs(Args):
    group: Annotated[str, StringConstraints(min_length=1, max_length=255)] | None = None  # name or ID
    tags: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=32)]], Field(max_length=20)] = []
    os: Literal["linux", "windows"] | None = None
    state: Literal["reachable", "unreachable", "not_monitored"] | None = None


class GetServerArgs(Args):
    server: ServerRef


def _uuid(ref: str) -> UUID | None:
    try:
        return UUID(ref)
    except ValueError:
        return None


def _time(value: datetime | None) -> str | None:
    return None if value is None else iso(value)


async def resolve_server(db: AsyncSession, identity: Identity, ref: str) -> Server:
    """The server named by `ref`, an ID or a name in any case. One the person does not see, or of a group closed to
    the session's profile, is refused as blocked, with the same reason as one that does not exist."""
    server_id = _uuid(ref)
    condition = Server.id == server_id if server_id is not None else func.lower(Server.name) == ref.lower()
    server = await db.scalar(select(Server).where(condition))
    if server is None:
        raise ToolRefused(SERVER_NOT_FOUND)
    blocked = blocked_in(identity, server.server_group_id)
    if blocked is not None:
        raise ToolRefused(SERVER_NOT_FOUND, blocked=True, server=server, detail=blocked)
    return server


def in_open_groups(query, identity: Identity):
    """The query of servers, narrowed to the groups the session may work in."""
    groups = open_groups(identity)
    if groups is not None:
        return query.where(Server.server_group_id.in_(groups))
    if identity.closed_groups:
        return query.where(Server.server_group_id.not_in(identity.closed_groups))
    return query


def server_view(server: Server, group_name: str, tags: list[str], status: ServerStatus | None) -> dict[str, Any]:
    return {
        "id": str(server.id),
        "name": server.name,
        "group": group_name,
        "os": server.os,
        "role": server.role,
        "tags": tags,
        "state": None if status is None else status.state,
        "reason": None if status is None else status.reason,
        "since": None if status is None else _time(status.since),
        "last_sample_at": None if status is None else _time(status.last_sample_at),
        "host_key_state": host_key_state(server),
    }


def _servers_query():
    return (
        select(Server, ServerGroup.name, ServerStatus)
        .join(ServerGroup, ServerGroup.id == Server.server_group_id)
        .outerjoin(ServerStatus, ServerStatus.server_id == Server.id)
    )


async def list_servers(db: AsyncSession, identity: Identity, args: ListServersArgs, now: datetime) -> ToolResult:
    query = in_open_groups(_servers_query(), identity)
    if args.group is not None:
        group_id = _uuid(args.group)
        by_name = func.lower(ServerGroup.name) == args.group.lower()
        query = query.where(or_(by_name, ServerGroup.id == group_id) if group_id is not None else by_name)
    for tag in {tag.lower() for tag in args.tags}:
        query = query.where(Server.id.in_(select(ServerTag.server_id).where(ServerTag.tag == tag)))
    if args.os is not None:
        query = query.where(Server.os == args.os)
    if args.state is not None:
        query = query.where(ServerStatus.state == args.state)
    rows = (await db.execute(query.order_by(func.lower(Server.name), Server.id).limit(MAX_SERVERS + 1))).all()
    truncated = len(rows) > MAX_SERVERS
    rows = rows[:MAX_SERVERS]
    tags = await tags_of(db, [server.id for server, _, _ in rows])
    servers = [server_view(server, group, tags.get(server.id, []), status) for server, group, status in rows]
    return ToolResult(
        answer={"servers": servers, "truncated": truncated}, counts={"servers": len(servers)}, truncated=truncated
    )


async def get_server(db: AsyncSession, identity: Identity, args: GetServerArgs, now: datetime) -> ToolResult:
    server = await resolve_server(db, identity, args.server)
    _, group, status = (await db.execute(_servers_query().where(Server.id == server.id))).one()
    tags = await tags_of(db, [server.id])
    overview = (await read_overview(db, [server.id], now=now))[server.id].overview
    seen = overview.time is not None
    latest = {
        "time": _time(overview.time),
        "cpu": overview.cpu if seen else None,
        "mem": overview.mem if seen else None,
        "load": overview.load if seen else None,
        "disk": {"mount": overview.disk.mount, "percent": overview.disk.percent} if seen and overview.disk else None,
        "rx": overview.rx if seen else None,
        "tx": overview.tx if seen else None,
    }
    view = server_view(server, group, tags.get(server.id, []), status)
    # Commands run as the command account, which has full sudo, when one is set; else as megoo, which has none.
    command_account = server.connection_settings.get("command_account")
    answer = {
        **view,
        "latest": latest,
        "command_account": command_account,
        "command_account_has_sudo": command_account is not None,
    }
    return ToolResult(answer=answer, counts={"servers": 1}, server=server)


LIST_SERVERS = ToolSpec(
    name="list_servers",
    description="Lists the servers you may see, by name, filtered by group, tags, operating system or monitoring state.",
    arguments=ListServersArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run=list_servers,
)

GET_SERVER = ToolSpec(
    name="get_server",
    description=(
        "Shows one server, named by its name or ID, with its monitoring state, its newest readings, and the "
        "`command_account` approved commands run as (null: megoo, without sudo) and whether it has sudo."
    ),
    arguments=GetServerArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run=get_server,
)
