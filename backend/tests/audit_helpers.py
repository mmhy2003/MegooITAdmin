"""Shared helpers of the audit suite: events written through the real writer, so they are chained like any other."""

from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select

from app.access.permissions import USUAL, Access, GroupGrant, GroupRole, PlatformRole
from app.audit import Actor, AuditChainHead, AuditEvent, Event, record
from app.audit.chain import event_hash
from app.core.db import SessionLocal


async def put_event(*, time: datetime | None = None, **fields: Any) -> AuditEvent:
    """Records one event built from `fields` (an Alice actor and `server.changed` unless given) in its own
    transaction, commits, and returns its row.

    With `time`, the event is chained like record() does but stamped with that time instead of now. Times never
    decrease along the chain, so put timed events in order and after every untimed one."""
    fields.setdefault("actor", Actor.human(7, "Alice"))
    fields.setdefault("action", "server.changed")
    event = Event(**fields)
    async with SessionLocal() as session:
        if time is None:
            row = await record(session, event)
        else:
            head = (
                await session.execute(select(AuditChainHead).where(AuditChainHead.id == 1).with_for_update())
            ).scalar_one()
            assert head.time is None or time >= head.time, "timed events go in order"
            time = time.replace(microsecond=time.microsecond // 1000 * 1000)
            columns = event.columns()
            seq = head.seq + 1
            digest = event_hash(seq, time, head.hash, columns)
            row = AuditEvent(seq=seq, time=time, prev_hash=head.hash, hash=digest, **columns)
            session.add(row)
            head.seq, head.hash, head.time = seq, digest, time
            await session.flush()
        await session.commit()
    return row


def as_reader(
    user_id: UUID,
    platform_role: PlatformRole | None = None,
    groups: dict[UUID, Literal["admin", "operator"]] | None = None,
) -> Access:
    """The Access of a reader with the given platform role and group roles, each with its role's usual switches."""
    roles = {gid: GroupRole(role) for gid, role in (groups or {}).items()}
    grants = {gid: GroupGrant(role=role, permissions=USUAL[role]) for gid, role in roles.items()}
    return Access(user_id=user_id, platform_role=platform_role, groups=MappingProxyType(grants))
