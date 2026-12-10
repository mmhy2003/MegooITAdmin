"""A server's allowlist of exact commands a person pre-approved: the gateway runs one without an approval when a step
names it exactly and no secret. Only a command the rules alone class as a server read, with no known secret path, is
taken, and only on an SSH server."""

from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import actions
from app.approvals.models import AllowlistEntry
from app.approvals.schemas import AllowlistEntryOut
from app.audit import Event, RiskClass, Target, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.db import flush_unique
from app.gateway.classifier import classify
from app.gateway.classifier.paths import mentions_secret_path
from app.inventory.models import Server


def _out(entry: AllowlistEntry, created_by: str | None) -> AllowlistEntryOut:
    return AllowlistEntryOut(id=entry.id, command=entry.command, created_by=created_by, created_at=entry.created_at)


def _event(request: Request, action: str, user: User, server: Server, entry: AllowlistEntry) -> Event:
    return auth_event(
        request,
        action,
        actor_of(user),
        mfa=True,
        target=Target(type="server", id=str(server.id), name=server.name),
        detail={"command": entry.command, "entry_id": str(entry.id)},
        context={"server_group_id": str(server.server_group_id)},
    )


async def _server(db: AsyncSession, server_id: UUID) -> Server:
    server = await db.get(Server, server_id)
    if server is None:
        raise HTTPException(404, "not_found")
    return server


async def list_entries(db: AsyncSession, server_id: UUID) -> list[AllowlistEntryOut]:
    """The server's live entries, newest first, with the name of who added each."""
    query = (
        select(AllowlistEntry, User.name)
        .join(User, User.id == AllowlistEntry.created_by_id)
        .where(AllowlistEntry.server_id == server_id, AllowlistEntry.removed_at.is_(None))
        .order_by(AllowlistEntry.created_at.desc(), AllowlistEntry.id)
    )
    return [_out(entry, name) for entry, name in await db.execute(query)]


async def add(db: AsyncSession, request: Request, user: User, server_id: UUID, command: str) -> AllowlistEntryOut:
    """Adds the command to the server's allowlist. 422 {"reason": "not_a_server_read", "rule"} unless the rules alone
    class it as a server read, 422 {"reason": "secret_path"} when it names a known secret path; 409 not_an_ssh_server
    for a Windows server, 409 exists when it is live already."""
    server = await _server(db, server_id)
    if server.os == "windows":
        raise HTTPException(409, "not_an_ssh_server")
    classification = await classify(command, (), None)
    if classification.risk_class != RiskClass.SERVER_READ:
        raise HTTPException(422, {"reason": "not_a_server_read", "rule": classification.rule})
    if mentions_secret_path(command):
        raise HTTPException(422, {"reason": "secret_path"})
    entry = AllowlistEntry(server_id=server.id, server_name=server.name, command=command, created_by_id=user.id)
    db.add(entry)
    await flush_unique(db, "command_allowlist_live_key", "exists")
    await db.refresh(entry)
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, actions.ALLOWLIST_ADDED, user, server, entry))
    return _out(entry, user.name)


async def remove(db: AsyncSession, request: Request, user: User, server_id: UUID, entry_id: UUID) -> None:
    """Removes a live entry of the server; the row stays as the record. Unknown, of another server or already
    removed: 404."""
    server = await _server(db, server_id)
    entry = await db.scalar(
        select(AllowlistEntry)
        .where(
            AllowlistEntry.id == entry_id,
            AllowlistEntry.server_id == server.id,
            AllowlistEntry.removed_at.is_(None),
        )
        .with_for_update()
    )
    if entry is None:
        raise HTTPException(404, "not_found")
    entry.removed_at = func.now()
    entry.removed_by_id = user.id
    await db.flush()
    await record(db, _event(request, actions.ALLOWLIST_REMOVED, user, server, entry))
