"""The routes under /api/servers/{server_id}/desktop-accounts: the Owner, and an Admin in the server's group, list,
add, change and remove the accounts a desktop signs in with. A person with Connect desktop reads what a server's
desktop needs. No route returns a password, not even in a 422."""

from collections.abc import Callable, Coroutine
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from app.access.deps import require_grant, require_group_admin
from app.access.permissions import Permission
from app.audit import audited
from app.auth import clock
from app.auth.deps import CurrentSession, CurrentUser
from app.core.db import DbSession
from app.desktop import accounts
from app.desktop.params import desktop_protocol
from app.desktop.schemas import (
    DesktopAccessOut,
    DesktopAccountChoice,
    DesktopAccountIn,
    DesktopAccountOut,
    DesktopAccountPatch,
)
from app.inventory import actions
from app.inventory.deps import group_of_server
from app.inventory.models import Server, ServerGroup
from app.remote import verification
from app.remote.policy import allowed_at, local_time, policy_of


class _NoInputRoute(APIRoute):
    """pydantic puts the value it refused in each error's input, and FastAPI answers it in the 422: a password too
    long would come back in the response, and in a proxy's log. The errors keep everything else."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
                raise RequestValidationError(errors) from None

        return route


router = APIRouter(route_class=_NoInputRoute)

admin = Depends(require_group_admin(group=group_of_server))


@router.get(
    "/servers/{server_id}/desktop-access",
    dependencies=[Depends(require_grant(Permission.CONNECT_RDP, group=group_of_server))],
)
async def read_desktop_access(server_id: UUID, db: DbSession, session: CurrentSession) -> DesktopAccessOut:
    """The protocol, the accounts a desktop may sign in with and the group's policy, as it stands now for this
    browser. Not audited: it only reads. A server without a desktop: 409 desktop_off."""
    server = await db.get(Server, server_id)
    if server is None:  # removed since the guard looked
        raise HTTPException(404, "not_found")
    protocol = desktop_protocol(server)
    if protocol is None:
        raise HTTPException(409, "desktop_off")
    group = await db.get(ServerGroup, server.server_group_id)
    policy = policy_of(group)
    now = clock.now()
    return DesktopAccessOut(
        protocol=protocol,
        accounts=[DesktopAccountChoice(id=a.id, label=a.label) for a in await accounts.list_accounts(db, server.id)],
        require_reason=policy.require_reason,
        require_second_factor=policy.require_second_factor,
        second_factor_fresh_until=await verification.fresh_until(db, session.id, group.id),
        hours=policy.hours,
        hours_allow_now=allowed_at(policy.hours, now),
        local_time=local_time(policy.hours, now) if policy.hours else None,
        idle_minutes=policy.idle_minutes,
        clipboard=policy.desktop_clipboard,
        drive=policy.desktop_drive and protocol == "rdp",
    )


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
