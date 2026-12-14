"""Shared helpers of the audit suite: events written through the real writer, so they are chained like any other."""

from typing import Any

from app.audit import Actor, AuditEvent, Event, record
from app.core.db import SessionLocal


async def put_event(**fields: Any) -> AuditEvent:
    """Records one event built from `fields` (an Alice actor and `server.changed` unless given) in its own
    transaction, commits, and returns its row."""
    fields.setdefault("actor", Actor.human(7, "Alice"))
    fields.setdefault("action", "server.changed")
    async with SessionLocal() as session:
        row = await record(session, Event(**fields))
        await session.commit()
    return row
