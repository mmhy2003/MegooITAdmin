"""The routes /api/servers/{server_id}/units, /containers/live and /units/{unit}/log-lines: who holds View processes
in a server's group reads its systemd units, or its containers with their CPU time and memory, for the Services and
Containers tabs; who holds View logs reads a unit's last log lines. The process hub lists them on the server: the
route asks on REQUESTS and waits for the answer on the request's own channel. A failed listing answers 200 with its
reason, empty lists and no read_at; only access answers with an error status. A listing records no event; a unit's
log lines leave the server, so reading them records logs.unit_lines_read, a failure included."""

import uuid
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import AfterValidator

from app.access.deps import require_grant
from app.access.permissions import Permission
from app.audit import Event, Result, Target, record, source_of
from app.auth.deps import CurrentUser
from app.auth.service import actor_of
from app.core.ask import ask
from app.core.db import DbSession
from app.inventory.deps import group_of_server
from app.inventory.models import Server, ServerGroup
from app.logs.actions import LOGS_UNIT_LINES_READ
from app.processes.listing import check_unit
from app.processes.protocol import (
    LISTING,
    REQUESTS,
    ContainersListed,
    ListingFailed,
    ListingRequest,
    UnitLinesRead,
    UnitLinesRequest,
    UnitsListed,
    listing_channel,
)
from app.processes.schemas import LISTING_STATUSES, LiveContainersOut, UnitLinesOut, UnitsOut

ANSWER_TIMEOUT = 25.0  # seconds the worker has to answer, above its own 20 s listing timeout

router = APIRouter(prefix="/servers/{server_id}")
viewer = Depends(require_grant(Permission.VIEW_PROCESSES, group=group_of_server))
log_viewer = Depends(require_grant(Permission.VIEW_LOGS, group=group_of_server))
UnitName = Annotated[str, Path(), AfterValidator(check_unit)]


@router.get("/units", dependencies=[viewer])
async def list_units(server_id: UUID, db: DbSession) -> UnitsOut:
    server = await _linux(db, server_id)
    require_reason = await _require_reason(db, server)
    request = ListingRequest(type="listing", request_id=uuid.uuid4().hex, server_id=server_id, what="units")
    answer = await _ask(request, UnitsListed)
    if isinstance(answer, str):
        return UnitsOut(status=answer, read_at=None, truncated=False, require_reason=require_reason, units=[])
    return UnitsOut(status="ok", read_at=answer.read_at, truncated=answer.truncated, require_reason=require_reason,
                    units=answer.units)


@router.get("/containers/live", dependencies=[viewer])
async def list_containers(server_id: UUID, db: DbSession) -> LiveContainersOut:
    server = await _linux(db, server_id)
    require_reason = await _require_reason(db, server)
    request = ListingRequest(type="listing", request_id=uuid.uuid4().hex, server_id=server_id, what="containers")
    answer = await _ask(request, ContainersListed)
    if isinstance(answer, str):
        return LiveContainersOut(status=answer, read_at=None, clock=None, require_reason=require_reason, containers=[])
    return LiveContainersOut(status="ok", read_at=answer.read_at, clock=answer.clock, require_reason=require_reason,
                             containers=answer.containers)


@router.get("/units/{unit}/log-lines", dependencies=[log_viewer])
async def read_unit_lines(
    server_id: UUID, unit: UnitName, request: Request, db: DbSession, user: CurrentUser
) -> UnitLinesOut:
    server = await _linux(db, server_id)
    asked = UnitLinesRequest(type="unit_lines", request_id=uuid.uuid4().hex, server_id=server_id, unit=unit)
    answer = await _ask(asked, UnitLinesRead)
    if isinstance(answer, str):
        out = UnitLinesOut(status=answer, read_at=None, lines=[])
    else:
        out = UnitLinesOut(status="ok", read_at=answer.read_at, lines=answer.lines)
    event = Event(
        action=LOGS_UNIT_LINES_READ,
        actor=actor_of(user),
        result=Result.SUCCESS if out.status == "ok" else Result.FAILURE,
        target=Target(type="server", id=str(server.id), name=server.name),
        context={"server_group_id": str(server.server_group_id)},
        source=source_of(request, auth_method="password", mfa=True),
        result_detail={"unit": unit, "status": out.status},
    )
    await record(db, event)
    return out


async def _linux(db: DbSession, server_id: UUID) -> Server:
    """The server (the guard saw it); 409 not_an_ssh_server unless Linux."""
    server = await db.get(Server, server_id)
    if server.os != "linux":
        raise HTTPException(409, "not_an_ssh_server")
    return server


async def _require_reason(db: DbSession, server: Server) -> bool:
    """The group's "Require a reason" switch."""
    return (await db.get(ServerGroup, server.server_group_id)).session_require_reason


async def _ask[T](request: ListingRequest | UnitLinesRequest, expected: type[T]) -> T | str:
    """The worker's answer, or why there is none: worker_unavailable when Valkey fails, nobody receives the request,
    or no answer comes within ANSWER_TIMEOUT; a reason outside LISTING_STATUSES, not_found and not_an_ssh_server
    included, and an answer other than `expected` are "failed"."""
    answer = await ask(REQUESTS, listing_channel(request.request_id), request, LISTING, request_id=request.request_id,
                       timeout=ANSWER_TIMEOUT)
    if answer is None:
        return "worker_unavailable"
    if isinstance(answer, ListingFailed):
        return answer.reason if answer.reason in LISTING_STATUSES and answer.reason != "ok" else "failed"
    return answer if isinstance(answer, expected) else "failed"
