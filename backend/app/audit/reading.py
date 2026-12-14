"""Reading the audit log: what one reader may see, the filters of the Audit page and a keyset page of events."""

import base64
import binascii
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, and_, or_, select, true, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access, GroupRole
from app.audit.models import AuditEvent

RELATIVE = {"1h": timedelta(hours=1), "7d": timedelta(days=7)}


class Filters(BaseModel):
    """The query string of the event views."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    range: Literal["1h", "today", "7d", "custom"] = "7d"
    since: datetime | None = None  # with until, required for today and custom
    until: datetime | None = None


def window(f: Filters, now: datetime) -> tuple[datetime, datetime | None]:
    """The time range the filters ask for: since, and until when it is bounded."""
    if f.range in RELATIVE:
        return now - RELATIVE[f.range], None
    if f.since is None or f.until is None or f.until < f.since:
        raise HTTPException(422, "bad_range")
    return f.since, f.until


def scope(access: Access) -> ColumnElement[bool]:
    """The events the reader may see: all of them with a platform role, else their own activity and the events of
    the groups where they are Admin."""
    if access.platform_role is not None:
        return true()
    me = str(access.user_id)
    admin_groups = [str(gid) for gid, grant in access.groups.items() if grant.role == GroupRole.ADMIN]
    return or_(
        and_(AuditEvent.actor_type == "human", AuditEvent.actor_id == me),
        AuditEvent.on_behalf_of_id == me,
        *[AuditEvent.context.contains({"server_group_id": gid}) for gid in admin_groups],
        and_(AuditEvent.target_type == "server_group", AuditEvent.target_id.in_(admin_groups)),
    )


def encode_cursor(time: datetime, seq: int) -> str:
    return base64.urlsafe_b64encode(f"{time.isoformat()}|{seq}".encode()).decode()


def decode_cursor(text: str) -> tuple[datetime, int]:
    try:
        time, seq = base64.urlsafe_b64decode(text.encode()).decode().split("|")
        parsed = datetime.fromisoformat(time)
        if parsed.tzinfo is None:
            raise ValueError("a cursor's time has its offset")
        return parsed, int(seq)
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise HTTPException(422, "bad_cursor") from exc


async def page(
    db: AsyncSession,
    access: Access,
    f: Filters,
    *,
    limit: int = 50,
    before: str | None = None,
    extra: Iterable[ColumnElement[bool]] = (),
    now: datetime | None = None,
) -> tuple[list[AuditEvent], str | None]:
    """Up to `limit` events the reader may see, newest first, older than the `before` cursor; and the cursor of
    the next page, None on the last one."""
    since, until = window(f, now or datetime.now(UTC))
    where = [scope(access), AuditEvent.time >= since, *extra]
    if until is not None:
        where.append(AuditEvent.time <= until)
    if before is not None:
        where.append(tuple_(AuditEvent.time, AuditEvent.seq) < tuple_(*decode_cursor(before)))
    query = select(AuditEvent).where(*where).order_by(AuditEvent.time.desc(), AuditEvent.seq.desc()).limit(limit + 1)
    events = list((await db.execute(query)).scalars())
    if len(events) <= limit:
        return events, None
    events = events[:limit]
    return events, encode_cursor(events[-1].time, events[-1].seq)


async def one(db: AsyncSession, access: Access, seq: int) -> AuditEvent:
    """The event with this number, when the reader may see it. A hidden event answers like a missing one."""
    event = (await db.execute(select(AuditEvent).where(AuditEvent.seq == seq, scope(access)))).scalar_one_or_none()
    if event is None:
        raise HTTPException(404, "not_found")
    return event
