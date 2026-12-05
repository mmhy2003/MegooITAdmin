"""A group's protected process names: how an Admin lists, adds and removes them, and how the feed and the actions
read them. A process whose name is one of its group's names is protected (app.processes.protection)."""

from collections.abc import Iterable
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.audit import Event, Target, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.db import flush_unique
from app.inventory.models import ServerGroup
from app.processes import audit
from app.processes.models import ProtectedProcessName
from app.processes.schemas import NameIn, NameOut, ProtectedOut

MAX_NAMES = 50


async def names_of(db: AsyncSession, group_ids: Iterable[UUID]) -> dict[UUID, frozenset[str]]:
    """The names of each asked group; a group without any is absent."""
    query = select(ProtectedProcessName.server_group_id, ProtectedProcessName.name).where(
        ProtectedProcessName.server_group_id.in_(list(group_ids))
    )
    names: dict[UUID, set[str]] = {}
    for group_id, name in await db.execute(query):
        names.setdefault(group_id, set()).add(name)
    return {group_id: frozenset(found) for group_id, found in names.items()}


def _out(row: ProtectedProcessName) -> NameOut:
    return NameOut(id=row.id, name=row.name, created_at=row.created_at)


async def _lock_group(db: AsyncSession, group_id: UUID) -> ServerGroup:
    """The group, locked until the commit, so two Admins cannot pass the count together. None: 404."""
    group = await db.scalar(select(ServerGroup).where(ServerGroup.id == group_id).with_for_update())
    if group is None:
        raise HTTPException(404, "not_found")
    return group


def _event(
    request: Request,
    action: str,
    user: User,
    group: ServerGroup,
    before: str | None,
    after: str | None,
    name_id: UUID,
) -> Event:
    return auth_event(
        request,
        action,
        actor_of(user),
        mfa=True,
        target=Target(type="server_group", id=str(group.id), name=group.name),
        change={"name": {"before": before, "after": after}},
        detail={"name_id": str(name_id)},
    )


async def list_names(db: AsyncSession, access: Access, group_id: UUID) -> ProtectedOut:
    """The group's names, by name, and whether the person manages them. No such group: 404."""
    if await db.scalar(select(ServerGroup.id).where(ServerGroup.id == group_id)) is None:
        raise HTTPException(404, "not_found")
    query = select(ProtectedProcessName).where(ProtectedProcessName.server_group_id == group_id)
    rows = await db.scalars(query.order_by(ProtectedProcessName.name))
    return ProtectedOut(can_manage=access.manages(group_id), names=[_out(row) for row in rows])


async def add_name(db: AsyncSession, request: Request, user: User, group_id: UUID, body: NameIn) -> NameOut:
    """Adds a name to the group. MAX_NAMES already: 409 too_many_names; the same one: 409 name_exists."""
    group = await _lock_group(db, group_id)
    count = select(func.count()).select_from(ProtectedProcessName).where(
        ProtectedProcessName.server_group_id == group.id
    )
    if await db.scalar(count) >= MAX_NAMES:
        raise HTTPException(409, "too_many_names")
    row = ProtectedProcessName(server_group_id=group.id, name=body.name)
    db.add(row)
    await flush_unique(db, "protected_process_names_server_group_id_name_key", "name_exists")
    await db.refresh(row)
    # record() last: it holds the audit chain lock until the commit.
    await record(db, _event(request, audit.PROTECTED_NAME_ADDED, user, group, None, row.name, row.id))
    return _out(row)


async def remove_name(db: AsyncSession, request: Request, user: User, group_id: UUID, name_id: UUID) -> None:
    """Removes one of the group's names. None of that ID in this group: 404."""
    group = await _lock_group(db, group_id)
    row = await db.scalar(
        select(ProtectedProcessName).where(
            ProtectedProcessName.id == name_id, ProtectedProcessName.server_group_id == group.id
        )
    )
    if row is None:
        raise HTTPException(404, "not_found")
    await db.delete(row)
    await db.flush()
    await record(db, _event(request, audit.PROTECTED_NAME_REMOVED, user, group, row.name, None, row.id))
