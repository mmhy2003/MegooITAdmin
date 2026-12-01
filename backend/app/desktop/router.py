"""The routes under /api/servers/{server_id}/desktop-accounts: the Owner, and an Admin in the server's group, list,
add, change and remove the accounts a desktop signs in with. No route returns a password."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.access.deps import require_group_admin
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.desktop import accounts
from app.desktop.schemas import DesktopAccountIn, DesktopAccountOut, DesktopAccountPatch
from app.inventory import actions
from app.inventory.deps import group_of_server

router = APIRouter()

admin = Depends(require_group_admin(group=group_of_server))


@router.get("/servers/{server_id}/desktop-accounts", dependencies=[admin])
async def list_accounts(server_id: UUID, db: DbSession) -> list[DesktopAccountOut]:
    return await accounts.list_accounts(db, server_id)


@router.post(
    "/servers/{server_id}/desktop-accounts",
    status_code=201,
    dependencies=[admin, audited(actions.SERVER_DESKTOP_ACCOUNT_ADDED)],
)
async def add_account(
    server_id: UUID, body: DesktopAccountIn, request: Request, db: DbSession, user: CurrentUser
) -> DesktopAccountOut:
    server = await accounts.locked_server(db, server_id)
    return await accounts.add_account(db, request, user, server, body)


@router.patch(
    "/servers/{server_id}/desktop-accounts/{account_id}",
    dependencies=[admin, audited(actions.SERVER_DESKTOP_ACCOUNT_CHANGED)],
)
async def change_account(
    server_id: UUID, account_id: UUID, body: DesktopAccountPatch, request: Request, db: DbSession, user: CurrentUser
) -> DesktopAccountOut:
    server = await accounts.locked_server(db, server_id)
    return await accounts.change_account(db, request, user, server, account_id, body)


@router.delete(
    "/servers/{server_id}/desktop-accounts/{account_id}",
    status_code=204,
    dependencies=[admin, audited(actions.SERVER_DESKTOP_ACCOUNT_REMOVED)],
)
async def remove_account(
    server_id: UUID, account_id: UUID, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    server = await accounts.locked_server(db, server_id)
    await accounts.remove_account(db, request, user, server, account_id)
    return Response(status_code=204)
