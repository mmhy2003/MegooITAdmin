"""The routes under /api/servers/{server_id}/allowlist: the Owner and the Admins of the server's group list, add and
remove the exact read commands the gateway runs there without an approval."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.access.deps import require_group_admin
from app.approvals import actions, allowlist
from app.approvals.schemas import AllowlistEntryOut, AllowlistIn
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.inventory.deps import group_of_server

router = APIRouter(prefix="/servers/{server_id}/allowlist", tags=["approvals"])

admin = Depends(require_group_admin(group=group_of_server))


@router.get("", dependencies=[admin])
async def list_entries(server_id: UUID, db: DbSession) -> list[AllowlistEntryOut]:
    """The server's live entries, newest first. Not audited: it only reads."""
    return await allowlist.list_entries(db, server_id)


@router.post("", status_code=201, dependencies=[admin, audited(actions.ALLOWLIST_ADDED)])
async def add_entry(
    server_id: UUID, body: AllowlistIn, request: Request, db: DbSession, user: CurrentUser
) -> AllowlistEntryOut:
    return await allowlist.add(db, request, user, server_id, body.command)


@router.delete("/{entry_id}", status_code=204, dependencies=[admin, audited(actions.ALLOWLIST_REMOVED)])
async def remove_entry(server_id: UUID, entry_id: UUID, request: Request, db: DbSession, user: CurrentUser) -> Response:
    await allowlist.remove(db, request, user, server_id, entry_id)
    return Response(status_code=204)
