"""A server's desktop accounts, between the routes and the table: up to MAX_ACCOUNTS user names, each with a domain
and a vault-held password, which only the executor opens. Each change is an event of the server that names the account and never
holds its password: a new password shows only that it changed."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import Event, Target, changes, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.db import flush_refusing
from app.desktop.models import DesktopAccount
from app.desktop.schemas import DesktopAccountIn, DesktopAccountOut, DesktopAccountPatch
from app.inventory import actions
from app.inventory.models import Server
from app.vault import keys
from app.vault.sealing import seal_value

MAX_ACCOUNTS = 8

# The index a request that won the race past the check runs into.
REFUSALS = {"server_desktop_accounts_name_key": (409, "account_exists")}


def label_of(account: DesktopAccount) -> str:
    """How a person picks the account: DOMAIN\\user, user, or "VNC password" without a user name."""
    if account.username is None:
        return "VNC password"
    return account.username if account.domain is None else f"{account.domain}\\{account.username}"


def _out(account: DesktopAccount) -> DesktopAccountOut:
    return DesktopAccountOut(
        id=account.id,
        username=account.username,
        domain=account.domain,
        label=label_of(account),
        created_at=account.created_at,
        updated_at=account.updated_at,
    )


def _names(account: DesktopAccount) -> dict[str, Any]:
    return {"username": account.username, "domain": account.domain}


def _event(
    request: Request, user: User, action: str, server: Server, account: DesktopAccount, change: dict | None = None
) -> Event:
    """An event of the server, in the context of its group, naming the account as it is after the change."""
    return auth_event(
        request,
        action,
        actor_of(user),
        mfa=True,
        target=Target(type="server", id=str(server.id), name=server.name),
        change=change,
        detail={"account_id": str(account.id)} | _names(account),
        context={"server_group_id": str(server.server_group_id)},
    )


def _check_username(server: Server, username: str | None) -> None:
    """An RDP sign-in needs a user name; only a VNC password goes without one."""
    if server.os == "windows" and username is None:
        raise HTTPException(422, "username_required")


async def _seal(db: AsyncSession, account_id: UUID, password: str) -> bytes:
    """The password sealed to the vault for this account. No master key registered: 503 vault_not_ready."""
    try:
        return await seal_value(db, "desktop-password", account_id, password.encode())
    except keys.NoMasterKey:
        raise HTTPException(503, "vault_not_ready") from None


async def locked_server(db: AsyncSession, server_id: UUID) -> Server:
    """The server, locked until the commit, so two requests cannot both add the eighth account."""
    server = await db.scalar(select(Server).where(Server.id == server_id).with_for_update())
    if server is None:
        raise HTTPException(404, "not_found")
    return server


async def _account(db: AsyncSession, server: Server, account_id: UUID) -> DesktopAccount:
    query = select(DesktopAccount).where(DesktopAccount.id == account_id, DesktopAccount.server_id == server.id)
    account = await db.scalar(query.with_for_update())
    if account is None:
        raise HTTPException(404, "not_found")
    return account


async def list_accounts(db: AsyncSession, server_id: UUID) -> list[DesktopAccountOut]:
    """The server's accounts, oldest first."""
    query = select(DesktopAccount).where(DesktopAccount.server_id == server_id)
    accounts = await db.scalars(query.order_by(DesktopAccount.created_at, DesktopAccount.id))
    return [_out(account) for account in accounts]


async def account_count(db: AsyncSession, server_ids: Iterable[UUID]) -> dict[UUID, int]:
    """How many accounts each server holds, in one query. A server without any is not in the result."""
    query = (
        select(DesktopAccount.server_id, func.count())
        .where(DesktopAccount.server_id.in_(list(server_ids)))
        .group_by(DesktopAccount.server_id)
    )
    return {server_id: count for server_id, count in (await db.execute(query)).all()}


async def add_account(
    db: AsyncSession, request: Request, user: User, server: Server, body: DesktopAccountIn
) -> DesktopAccountOut:
    _check_username(server, body.username)
    count = await db.scalar(select(func.count()).where(DesktopAccount.server_id == server.id))
    if count >= MAX_ACCOUNTS:
        raise HTTPException(409, "too_many_accounts")
    # The id is the sealed password's associated data, so it is chosen before the row is written.
    account_id = uuid4()
    account = DesktopAccount(
        id=account_id,
        server_id=server.id,
        username=body.username,
        domain=body.domain,
        password=await _seal(db, account_id, body.password.get_secret_value()),
    )
    db.add(account)
    await flush_refusing(db, REFUSALS)
    await db.refresh(account)
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, user, actions.SERVER_DESKTOP_ACCOUNT_ADDED, server, account))
    return _out(account)


async def change_account(
    db: AsyncSession, request: Request, user: User, server: Server, account_id: UUID, body: DesktopAccountPatch
) -> DesktopAccountOut:
    """Changes the fields sent. A password sent is always a change: it is not compared with the one kept. Nothing
    differs: 409."""
    account = await _account(db, server, account_id)
    before = _names(account)
    after = before | body.model_dump(include={"username", "domain"} & body.model_fields_set)
    change = changes(before, after) or {}
    if body.password is not None:
        change["password"] = {"before": "set", "after": "changed"}
    if not change:
        raise HTTPException(409, "no_change")
    _check_username(server, after["username"])

    account.username, account.domain = after["username"], after["domain"]
    if body.password is not None:
        account.password = await _seal(db, account.id, body.password.get_secret_value())
    account.updated_at = func.now()
    await flush_refusing(db, REFUSALS)
    await db.refresh(account)
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, user, actions.SERVER_DESKTOP_ACCOUNT_CHANGED, server, account, change))
    return _out(account)


async def remove_account(db: AsyncSession, request: Request, user: User, server: Server, account_id: UUID) -> None:
    account = await _account(db, server, account_id)
    event = _event(request, user, actions.SERVER_DESKTOP_ACCOUNT_REMOVED, server, account)
    await db.delete(account)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(db, event)
