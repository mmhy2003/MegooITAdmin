"""The routes under /api/server-groups/{group_id}/protected-processes: the group's members list the protected process
names; the Owner and the group's Admins add and remove them."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.access.deps import CurrentAccess, require_group_admin, require_group_visible
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.processes import audit, protected
from app.processes.schemas import NameIn, NameOut, ProtectedOut

router = APIRouter(prefix="/server-groups/{group_id}/protected-processes")


@router.get("", dependencies=[Depends(require_group_visible())])
async def list_names(group_id: UUID, db: DbSession, access: CurrentAccess) -> ProtectedOut:
    return await protected.list_names(db, access, group_id)


@router.post(
    "", status_code=201, dependencies=[Depends(require_group_admin()), audited(audit.PROTECTED_NAME_ADDED)]
)
async def add_name(group_id: UUID, body: NameIn, request: Request, db: DbSession, user: CurrentUser) -> NameOut:
    return await protected.add_name(db, request, user, group_id, body)


@router.delete(
    "/{name_id}",
    status_code=204,
    dependencies=[Depends(require_group_admin()), audited(audit.PROTECTED_NAME_REMOVED)],
)
async def remove_name(group_id: UUID, name_id: UUID, request: Request, db: DbSession, user: CurrentUser) -> Response:
    await protected.remove_name(db, request, user, group_id, name_id)
    return Response(status_code=204)
