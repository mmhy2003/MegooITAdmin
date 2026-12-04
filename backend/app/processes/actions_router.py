"""The routes /api/servers/{server_id}/processes/{pid}/signal and /priority: who holds Manage processes in a server's
group ends, kills, signals or re-prioritises one of its processes (app.processes.actions). Each request is one audit
event, a refusal included."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request

from app.access.deps import require_grant
from app.access.permissions import Permission
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.inventory.deps import group_of_server
from app.processes import actions, audit
from app.processes.schemas import ActionOut, PriorityIn, SignalIn

router = APIRouter(prefix="/servers/{server_id}/processes/{pid}")
manager = Depends(require_grant(Permission.MANAGE_PROCESSES, group=group_of_server))
Pid = Annotated[int, Path(ge=1)]


@router.post("/signal", dependencies=[manager, audited(audit.PROCESSES_SIGNAL_SENT)])
async def send_signal(
    server_id: UUID, pid: Pid, body: SignalIn, request: Request, db: DbSession, user: CurrentUser
) -> ActionOut:
    return await actions.act(db, request, user, server_id, pid, body)


@router.post("/priority", dependencies=[manager, audited(audit.PROCESSES_PRIORITY_CHANGED)])
async def change_priority(
    server_id: UUID, pid: Pid, body: PriorityIn, request: Request, db: DbSession, user: CurrentUser
) -> ActionOut:
    return await actions.act(db, request, user, server_id, pid, body)
