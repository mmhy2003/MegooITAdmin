"""Builds documents from PostgreSQL's current state, a page of one entity at a time. A Draft keeps its texts apart from
what is not redacted: IDs, the reader list and fixed words. finished() redacts and only then cuts the title.

Queries name their columns, never a whole model: the indexer's role may read only those (migration 0042)."""

import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.models import RoleGrant
from app.auth.models import User
from app.inventory.models import Server, ServerGroup, ServerTag
from app.kb.redaction import mask_texts
from app.kb.schemas import MAX_BODY
from app.search import readers
from app.vault.models import Secret

logger = logging.getLogger("app.indexer")
TITLE = 200
AUDIT_DAYS = 90
INDEX_OF = {
    "server": "servers",
    "server_group": "servers",
    "kb_entry": "kb",
    "agent_session": "sessions",
    "remote_session": "sessions",
    "proposal": "approvals",
    "secret": "secrets",
    "user": "users",
    "audit_event": "audit",
}


@dataclass(frozen=True)
class Draft:
    id: str
    type: str
    readers: list[str]
    updated_at: datetime
    texts: dict[str, str | list[str]]  # "title" is always there
    group_ids: list[str] = field(default_factory=list)
    fixed: dict[str, Any] = field(default_factory=dict)


def audit_since(now: datetime) -> datetime:
    """Midnight UTC, 90 days back: the builder, the count and the clean-up share it."""
    midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=AUDIT_DAYS)


async def finished(drafts: Sequence[Draft]) -> list[dict]:
    """The documents, each text redacted. VaultError when the vault door does not answer."""
    flat: list[str] = []
    for draft in drafts:
        for name, value in draft.texts.items():
            for text in [value] if isinstance(value, str) else value:
                # Cut before redaction, it could keep half a secret.
                if len(text) > MAX_BODY:
                    logger.warning("Left out a text too long to redact: %s %s, %s", draft.type, draft.id, name)
                    text = ""
                flat.append(text)
    clean = iter(await mask_texts(None, flat) if flat else [])
    out = []
    for draft in drafts:
        texts = {
            name: next(clean) if isinstance(value, str) else [next(clean) for _ in value]
            for name, value in draft.texts.items()
        }
        texts["title"] = " ".join(texts["title"].split())[:TITLE]
        out.append(
            {
                "id": draft.id,
                "type": draft.type,
                "readers": draft.readers,
                "group_ids": draft.group_ids,
                "updated_at": int(draft.updated_at.timestamp()),
                **draft.fixed,
                **texts,
            }
        )
    return out


async def _servers(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    tags = defaultdict(list)
    for server_id, tag in await db.execute(
        select(ServerTag.server_id, ServerTag.tag).where(ServerTag.server_id.in_(ids)).order_by(ServerTag.tag)
    ):
        tags[server_id].append(tag)
    rows = await db.execute(
        select(
            Server.id, Server.name, Server.address, Server.os, Server.role, Server.updated_at,
            Server.server_group_id, ServerGroup.name.label("group"),
        )
        .join(ServerGroup, ServerGroup.id == Server.server_group_id)
        .where(Server.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "server", readers.of_group(r.server_group_id), r.updated_at,
            {"title": r.name, "address": r.address, "role": r.role or "", "group": r.group, "tags": tags[r.id]},
            [str(r.server_group_id)], {"os": r.os},
        )
        for r in rows
    ]


async def _groups(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    rows = await db.execute(
        select(ServerGroup.id, ServerGroup.name, ServerGroup.description, ServerGroup.created_at)
        .where(ServerGroup.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "server_group", readers.of_group(r.id), r.created_at,
            {"title": r.name, "description": r.description or ""}, [str(r.id)],
        )
        for r in rows
    ]


async def _users(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    roles = defaultdict(set)
    for user_id, role in await db.execute(
        select(RoleGrant.user_id, RoleGrant.role).where(RoleGrant.user_id.in_(ids))
    ):
        roles[user_id].add(role)
    rows = await db.execute(
        select(User.id, User.name, User.email, User.platform_role, User.disabled_at, User.created_at)
        .where(User.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "user", readers.of_user(), r.created_at, {"title": r.name, "email": r.email},
            fixed={
                "role": [r.platform_role] if r.platform_role else sorted(roles[r.id]),
                "disabled": r.disabled_at is not None,
            },
        )
        for r in rows
    ]


async def _secrets(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    rows = await db.execute(
        select(
            Secret.id, Secret.server_group_id, Secret.name, Secret.description, Secret.type, Secret.env_var,
            Secret.updated_at,
        )
        .where(Secret.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "secret", readers.of_secret(r.server_group_id), r.updated_at,
            {"title": r.name, "description": r.description or "", "env_var": r.env_var or ""},
            [str(r.server_group_id)] if r.server_group_id else [], {"kind": r.type},
        )
        for r in rows
    ]


Builder = Callable[[AsyncSession, list, datetime], Awaitable[list[Draft]]]
BUILDERS: dict[str, Builder] = {
    "server": _servers,
    "server_group": _groups,
    "secret": _secrets,
    "user": _users,
}
_KEYS = {
    "server": Server.id,
    "server_group": ServerGroup.id,
    "secret": Secret.id,
    "user": User.id,
}


async def build(db: AsyncSession, entity: str, ids: Sequence[str], now: datetime) -> dict[str, Draft]:
    """The drafts by ID. An ID that is not in the result has no document any more."""
    return {draft.id: draft for draft in await BUILDERS[entity](db, [UUID(i) for i in ids], now)}


async def page(db: AsyncSession, entity: str, after: str | None, limit: int, now: datetime) -> list[str]:
    """The next IDs of the entity, in the order of its key."""
    key = _KEYS[entity]
    where = [] if after is None else [key > UUID(after)]
    return [str(i) for i in await db.scalars(select(key).where(*where).order_by(key).limit(limit))]


async def count(db: AsyncSession, index: str, now: datetime) -> int:
    """How many documents the index should hold."""
    total = 0
    for entity, name in INDEX_OF.items():
        if name == index:
            total += await db.scalar(select(func.count(_KEYS[entity])))
    return total
