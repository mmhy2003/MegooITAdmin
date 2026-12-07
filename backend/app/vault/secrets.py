"""The secrets an Owner, or a group's Manage secrets holder, manages. A value is sealed on the way in and never read
back: no answer and no event holds it."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import NOT_FOUND
from app.access.permissions import Access, Permission
from app.audit import Target, changes, record
from app.audit.events import REDACTED
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.db import flush_refusing
from app.inventory.models import Server, ServerGroup
from app.vault import actions, keys
from app.vault.backend import DatabaseSecretBackend
from app.vault.env_names import is_reserved
from app.vault.models import Secret, SecretGrant, SecretUsage
from app.vault.schemas import SecretIn, SecretOut, SecretPatch, ServersIn, UsagePageOut, UseOut, ValueIn
from app.vault.value import SecretValue

# The constraints a request that won the race past a check would break, and their answers.
REFUSALS = {
    "secrets_name_key": (409, "secret_name_taken"),
    "secrets_server_group_id_fkey": (422, "unknown_group"),
    "secret_grants_server_group_check": (422, "server_not_in_group"),
    "secret_grants_server_id_fkey": (422, "unknown_server"),
}
PAGE = 50


def _fields(secret: Secret, group_name: str | None) -> dict[str, Any]:
    """The fields of a secret its events compare. Never the value."""
    return {
        "name": secret.name,
        "group": group_name,
        "type": secret.type,
        "description": secret.description,
        "env_var": secret.env_var,
        "rotate_by": None if secret.rotate_by is None else secret.rotate_by.isoformat(),
    }


def _target(secret: Secret) -> Target:
    return Target(type="secret", id=str(secret.id), name=secret.name)


def _context(secret: Secret) -> dict[str, str]:
    return {} if secret.server_group_id is None else {"server_group_id": str(secret.server_group_id)}


async def _server_names(db: AsyncSession, secret_id: UUID) -> tuple[list[UUID], list[str]]:
    """The servers the secret is allowed on, by name: their IDs and their sorted names. Tool rows do not count."""
    query = (
        select(Server.id, Server.name)
        .join(SecretGrant, SecretGrant.server_id == Server.id)
        .where(SecretGrant.secret_id == secret_id)
        .order_by(func.lower(Server.name), Server.id)
    )
    rows = (await db.execute(query)).all()
    return [row.id for row in rows], sorted(row.name for row in rows)


async def _check_servers(db: AsyncSession, access: Access, group_id: UUID | None, ids: list[UUID]) -> list[UUID]:
    """The servers to allow, once each in the order sent. A server that does not exist or that the person does not
    see answers 422 unknown_server; for a group secret, a server of another group answers 422 server_not_in_group."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return []
    groups = dict((await db.execute(select(Server.id, Server.server_group_id).where(Server.id.in_(wanted)))).all())
    if any(server_id not in groups or not access.sees(groups[server_id]) for server_id in wanted):
        raise HTTPException(422, "unknown_server")
    if group_id is not None and any(groups[server_id] != group_id for server_id in wanted):
        raise HTTPException(422, "server_not_in_group")
    return wanted


def _out(secret: Secret, group_name: str | None, server_ids: list[UUID], last_used_at: datetime | None) -> SecretOut:
    return SecretOut(
        id=secret.id,
        name=secret.name,
        group_id=secret.server_group_id,
        group_name=group_name,
        type=secret.type,
        description=secret.description,
        env_var=secret.env_var,
        rotate_by=secret.rotate_by,
        value_set_at=secret.value_set_at,
        created_at=secret.created_at,
        updated_at=secret.updated_at,
        server_ids=server_ids,
        last_used_at=last_used_at,
    )


async def list_secrets(db: AsyncSession, access: Access) -> list[SecretOut]:
    """The secrets the person manages, by name: every one for an Owner, else those of the groups where they hold
    Manage secrets. An Auditor manages none."""
    query = (
        select(Secret, ServerGroup.name)
        .outerjoin(ServerGroup, ServerGroup.id == Secret.server_group_id)
        .order_by(func.lower(Secret.name), Secret.id)
    )
    if not access.is_owner:
        managed = [g for g in access.groups if access.allows(Permission.MANAGE_SECRETS, g)]
        if not managed:
            return []
        query = query.where(Secret.server_group_id.in_(managed))
    rows = (await db.execute(query)).all()
    if not rows:
        return []
    secret_ids = [secret.id for secret, _ in rows]
    servers: dict[UUID, list[UUID]] = {}
    grants = (
        select(SecretGrant.secret_id, SecretGrant.server_id)
        .where(SecretGrant.secret_id.in_(secret_ids), SecretGrant.server_id.is_not(None))
        .order_by(SecretGrant.secret_id, SecretGrant.server_id)
    )
    for secret_id, server_id in (await db.execute(grants)).all():
        servers.setdefault(secret_id, []).append(server_id)
    uses = (
        select(SecretUsage.secret_id, func.max(SecretUsage.used_at))
        .where(SecretUsage.secret_id.in_(secret_ids))
        .group_by(SecretUsage.secret_id)
    )
    last_used = dict((await db.execute(uses)).all())
    return [
        _out(secret, group_name, servers.get(secret.id, []), last_used.get(secret.id))
        for secret, group_name in rows
    ]


async def create_secret(db: AsyncSession, request: Request, user: User, access: Access, body: SecretIn) -> SecretOut:
    """Stores the secret, seals its value and allows it on the servers sent, in one transaction."""
    if body.env_var is not None and is_reserved(body.env_var):
        raise HTTPException(422, "env_var_reserved")
    group_name = None
    if body.group_id is not None:
        group_name = await db.scalar(select(ServerGroup.name).where(ServerGroup.id == body.group_id))
        if group_name is None:
            raise HTTPException(422, "unknown_group")
    if await db.scalar(select(Secret.id).where(func.lower(Secret.name) == body.name.lower())) is not None:
        raise HTTPException(409, "secret_name_taken")
    server_ids = await _check_servers(db, access, body.group_id, body.server_ids)

    secret = Secret(
        server_group_id=body.group_id,
        name=body.name,
        type=body.type,
        description=body.description or None,
        env_var=body.env_var,
        rotate_by=body.rotate_by,
    )
    db.add(secret)
    await flush_refusing(db, REFUSALS)
    try:
        await DatabaseSecretBackend(db).put(secret.id, SecretValue(body.value.get_secret_value().encode()))
    except keys.NoMasterKey:
        raise HTTPException(503, "vault_not_ready") from None
    db.add_all(SecretGrant(secret_id=secret.id, server_id=server_id) for server_id in server_ids)
    await flush_refusing(db, REFUSALS)
    await db.refresh(secret)
    ids, names = await _server_names(db, secret.id)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SECRET_CREATED,
            actor_of(user),
            mfa=True,
            target=_target(secret),
            change=changes({}, _fields(secret, group_name) | {"servers": names}),
            context=_context(secret),
        ),
    )
    return _out(secret, group_name, ids, None)


async def _locked(db: AsyncSession, secret_id: UUID) -> tuple[Secret, str | None]:
    """The secret, locked until the commit, and its group's name. A secret gone since the guard answers 404."""
    row = (
        await db.execute(
            select(Secret, ServerGroup.name)
            .outerjoin(ServerGroup, ServerGroup.id == Secret.server_group_id)
            .where(Secret.id == secret_id)
            .with_for_update(of=Secret)
        )
    ).first()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return row[0], row[1]


async def _saved(db: AsyncSession, secret: Secret, group_name: str | None) -> SecretOut:
    """The secret as it now stands, with its servers and its last use."""
    await db.flush()
    await db.refresh(secret)
    ids, _ = await _server_names(db, secret.id)
    last_used = await db.scalar(select(func.max(SecretUsage.used_at)).where(SecretUsage.secret_id == secret.id))
    return _out(secret, group_name, ids, last_used)


async def update_secret(
    db: AsyncSession, request: Request, user: User, secret_id: UUID, body: SecretPatch
) -> SecretOut:
    """Changes the details sent; null clears one. The name, the group and the type never change."""
    secret, group_name = await _locked(db, secret_id)
    before = _fields(secret, group_name)
    sent = body.model_fields_set
    if "env_var" in sent and body.env_var is not None and is_reserved(body.env_var):
        raise HTTPException(422, "env_var_reserved")
    if "description" in sent:
        secret.description = body.description or None
    if "env_var" in sent:
        secret.env_var = body.env_var
    if "rotate_by" in sent:
        secret.rotate_by = body.rotate_by
    change = changes(before, _fields(secret, group_name))
    if change is None:
        raise HTTPException(409, "no_change")
    secret.updated_at = func.now()
    out = await _saved(db, secret, group_name)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SECRET_CHANGED,
            actor_of(user),
            mfa=True,
            target=_target(secret),
            change=change,
            context=_context(secret),
        ),
    )
    return out


async def rotate_secret(db: AsyncSession, request: Request, user: User, secret_id: UUID, body: ValueIn) -> SecretOut:
    """Seals the new value in place of the old one, which is gone at once. The same value again is still a
    rotation."""
    secret, group_name = await _locked(db, secret_id)
    try:
        await DatabaseSecretBackend(db).put(secret.id, SecretValue(body.value.get_secret_value().encode()))
    except keys.NoMasterKey:
        raise HTTPException(503, "vault_not_ready") from None
    change: dict[str, Any] = {"value": {"before": REDACTED, "after": REDACTED}}
    if body.rotate_by != secret.rotate_by:
        change["rotate_by"] = {
            "before": None if secret.rotate_by is None else secret.rotate_by.isoformat(),
            "after": None if body.rotate_by is None else body.rotate_by.isoformat(),
        }
    secret.rotate_by = body.rotate_by
    secret.value_set_at = secret.updated_at = func.now()
    out = await _saved(db, secret, group_name)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SECRET_ROTATED,
            actor_of(user),
            mfa=True,
            target=_target(secret),
            change=change,
            context=_context(secret),
        ),
    )
    return out


async def set_servers(
    db: AsyncSession, request: Request, user: User, access: Access, secret_id: UUID, body: ServersIn
) -> SecretOut:
    """Allows the secret on exactly the servers sent, as one whole. A tool's grant is never touched."""
    secret, group_name = await _locked(db, secret_id)
    wanted = await _check_servers(db, access, secret.server_group_id, body.server_ids)
    before_ids, before_names = await _server_names(db, secret.id)
    added = [server_id for server_id in wanted if server_id not in before_ids]
    removed = [server_id for server_id in before_ids if server_id not in wanted]
    if not added and not removed:
        raise HTTPException(409, "no_change")
    if removed:
        await db.execute(
            delete(SecretGrant).where(SecretGrant.secret_id == secret.id, SecretGrant.server_id.in_(removed))
        )
    db.add_all(SecretGrant(secret_id=secret.id, server_id=server_id) for server_id in added)
    await flush_refusing(db, REFUSALS)
    _, after_names = await _server_names(db, secret.id)
    out = await _saved(db, secret, group_name)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SECRET_GRANTS_CHANGED,
            actor_of(user),
            mfa=True,
            target=_target(secret),
            change={"servers": {"before": before_names, "after": after_names}},
            detail={"added": sorted(map(str, added)), "removed": sorted(map(str, removed))},
            context=_context(secret),
        ),
    )
    return out


async def delete_secret(db: AsyncSession, request: Request, user: User, secret_id: UUID) -> None:
    """Deletes the secret with its value, its allowed servers and its usage log. The event keeps every field, the
    servers, and how often and when it was last used."""
    secret, group_name = await _locked(db, secret_id)
    _, names = await _server_names(db, secret.id)
    uses, last_used = (
        await db.execute(
            select(func.count(), func.max(SecretUsage.used_at)).where(SecretUsage.secret_id == secret.id)
        )
    ).one()
    fields = _fields(secret, group_name) | {"servers": names}
    target, context = _target(secret), _context(secret)
    await db.delete(secret)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SECRET_DELETED,
            actor_of(user),
            mfa=True,
            target=target,
            change=changes(fields, {}),
            detail={"uses": uses, "last_used_at": None if last_used is None else last_used.isoformat()},
            context=context,
        ),
    )


async def usage_page(db: AsyncSession, secret_id: UUID, page: int) -> UsagePageOut:
    """One page of the secret's uses, newest first."""
    query = (
        select(SecretUsage)
        .where(SecretUsage.secret_id == secret_id)
        .order_by(SecretUsage.used_at.desc(), SecretUsage.id.desc())
        .limit(PAGE + 1)
        .offset((page - 1) * PAGE)
    )
    rows = (await db.scalars(query)).all()
    items = [
        UseOut(id=row.id, used_at=row.used_at, server_id=row.server_id, server_name=row.server_name, tool=row.tool)
        for row in rows[:PAGE]
    ]
    return UsagePageOut(items=items, has_more=len(rows) > PAGE)
