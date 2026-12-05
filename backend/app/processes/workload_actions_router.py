"""The routes /api/servers/{server_id}/units/{unit}/actions and /containers/{container_id}/actions: who holds Manage
services and containers in a server's group starts, stops, restarts, reloads, enables or disables one of its units,
and starts, stops or restarts one of its containers (app.processes.workload_actions). Each request is one audit event,
a refusal included."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request
from pydantic import AfterValidator

from app.access.deps import require_grant
from app.access.permissions import Permission
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.inventory.deps import group_of_server
from app.processes import audit, workload_actions
from app.processes.listing import check_unit
from app.processes.schemas import ContainerActionIn, UnitActionIn, WorkloadActionOut

router = APIRouter(prefix="/servers/{server_id}")
manager = Depends(require_grant(Permission.MANAGE_SERVICES, group=group_of_server))
UnitName = Annotated[str, Path(), AfterValidator(check_unit)]
# A full id only: megoo-ctl takes it, and a name would dodge the member check, which finds members by the id.
ContainerId = Annotated[str, Path(pattern="^[0-9a-f]{64}$")]


@router.post("/units/{unit}/actions", dependencies=[manager, audited(audit.UNITS_ACTION_SENT)])
async def act_on_unit(
    server_id: UUID, unit: UnitName, body: UnitActionIn, request: Request, db: DbSession, user: CurrentUser
) -> WorkloadActionOut:
    return await workload_actions.act_on_unit(db, request, user, server_id, unit, body)


@router.post("/containers/{container_id}/actions", dependencies=[manager, audited(audit.CONTAINERS_ACTION_SENT)])
async def act_on_container(
    server_id: UUID, container_id: ContainerId, body: ContainerActionIn, request: Request, db: DbSession,
    user: CurrentUser
) -> WorkloadActionOut:
    return await workload_actions.act_on_container(db, request, user, server_id, container_id, body)
