"""Reading the audit log: what one reader may see, the filters of the Audit page and a keyset page of events."""

import base64
import binascii
import ipaddress
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import ColumnElement, Text, and_, cast, func, or_, select, true, tuple_
from sqlalchemy.dialects.postgresql import CIDR
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access, GroupRole
from app.audit.catalog import CATEGORIES, OTHER, category_condition
from app.audit.events import ActorType, Result, RiskClass
from app.audit.models import AuditEvent
from app.audit.search import search_condition
from app.audit.tree import CHAIN_CAP, ids_of
from app.inventory.models import ServerTag

RELATIVE = {"1h": timedelta(hours=1), "7d": timedelta(days=7)}
# The events an export reads at a time.
EXPORT_BATCH = 1000


class Filters(BaseModel):
    """The query string of the event views."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    range: Literal["1h", "today", "7d", "custom"] = "7d"
    since: datetime | None = None  # with until, required for today and custom
    until: datetime | None = None
    q: str | None = None
    actor_type: ActorType | None = None
    actor: str | None = Field(None, pattern=r"^(user|profile|model|system):.+$")
    for_: UUID | None = Field(None, alias="for")
    person: UUID | None = None
    category: str | None = None
    action: str | None = None
    server: UUID | None = None
    group: UUID | None = None
    tag: str | None = None
    result: Result | None = None
    risk: RiskClass | None = None
    session: UUID | None = None
    ip: str | None = None

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str | None) -> str | None:
        if value is not None and value not in {category.key for category in (*CATEGORIES, OTHER)}:
            raise ValueError("unknown category")
        return value


def window(f: Filters, now: datetime) -> tuple[datetime, datetime | None]:
    """The time range the filters ask for: since, and until when it is bounded."""
    if f.range in RELATIVE:
        return now - RELATIVE[f.range], None
    if f.since is None or f.until is None or f.until < f.since:
        raise HTTPException(422, "bad_range")
    return f.since, f.until


def scope(access: Access, event: type[AuditEvent] = AuditEvent) -> ColumnElement[bool]:
    """The events the reader may see: all of them with a platform role, else their own activity and the events of
    the groups where they are Admin. `event` is audit_log or an alias of it, for a subquery."""
    if access.platform_role is not None:
        return true()
    me = str(access.user_id)
    admin_groups = [str(gid) for gid, grant in access.groups.items() if grant.role == GroupRole.ADMIN]
    return or_(
        and_(event.actor_type == "human", event.actor_id == me),
        event.on_behalf_of_id == me,
        *[event.context.contains({"server_group_id": gid}) for gid in admin_groups],
        and_(event.target_type == "server_group", event.target_id.in_(admin_groups)),
    )


def conditions(f: Filters, now: datetime) -> list[ColumnElement[bool]]:
    """The conditions on audit_log of the filters' time range and of every filter they set."""
    since, until = window(f, now)
    where = [AuditEvent.time >= since]
    if until is not None:
        where.append(AuditEvent.time <= until)
    if f.actor_type is not None:
        where.append(AuditEvent.actor_type == f.actor_type.value)
    if f.actor is not None:
        where.append(_actor(f.actor))
    if f.for_ is not None:
        where.append(AuditEvent.on_behalf_of_id == str(f.for_))
    if f.person is not None:
        person = str(f.person)
        mine = and_(AuditEvent.actor_type == "human", AuditEvent.actor_id == person)
        where.append(or_(mine, AuditEvent.on_behalf_of_id == person))
    if f.category is not None:
        where.append(category_condition(f.category))
    if f.action is not None:
        where.append(AuditEvent.action == f.action)
    if f.server is not None:
        where.append(or_(_target("server", f.server), AuditEvent.context.contains({"server_id": str(f.server)})))
    if f.group is not None:
        where.append(
            or_(AuditEvent.context.contains({"server_group_id": str(f.group)}), _target("server_group", f.group))
        )
    if f.tag is not None:
        tagged = select(cast(ServerTag.server_id, Text)).where(ServerTag.tag == f.tag)
        where.append(and_(AuditEvent.target_type == "server", AuditEvent.target_id.in_(tagged)))
    if f.result is not None:
        where.append(AuditEvent.result == f.result.value)
    if f.risk is not None:
        where.append(AuditEvent.risk_class == f.risk.value)
    if f.session is not None:
        session = str(f.session)
        where.append(
            or_(
                AuditEvent.context.contains({"agent_session_id": session}),
                AuditEvent.context.contains({"remote_session": session}),
                and_(
                    AuditEvent.target_type.in_(("agent_session", "remote_session")), AuditEvent.target_id == session
                ),
            )
        )
    if f.ip is not None:
        where.append(AuditEvent.source_ip.op("<<=")(cast(_network(f.ip), CIDR)))
    if f.q is not None and f.q.strip():
        where.append(search_condition(f.q))
    return where


def _actor(actor: str) -> ColumnElement[bool]:
    kind, name = actor.split(":", 1)
    if kind == "user":
        return and_(AuditEvent.actor_type == "human", AuditEvent.actor_id == name)
    if kind == "system":
        return and_(AuditEvent.actor_type == "system", AuditEvent.actor_name == name)
    # An agent's details hold its profile and its model (Actor.agent).
    return and_(AuditEvent.actor_type == "agent", AuditEvent.actor_details[kind].astext == name)


def _target(kind: str, id: UUID) -> ColumnElement[bool]:
    return and_(AuditEvent.target_type == kind, AuditEvent.target_id == str(id))


def _network(text: str) -> str:
    """The network an address filter names; a single address is a network of one."""
    try:
        return str(ipaddress.ip_network(text, strict=False))
    except ValueError as exc:
        raise HTTPException(422, "bad_address") from exc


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
    where = [scope(access), *conditions(f, now or datetime.now(UTC)), *extra]
    if before is not None:
        where.append(tuple_(AuditEvent.time, AuditEvent.seq) < tuple_(*decode_cursor(before)))
    query = select(AuditEvent).where(*where).order_by(AuditEvent.time.desc(), AuditEvent.seq.desc()).limit(limit + 1)
    events = list((await db.execute(query)).scalars())
    if len(events) <= limit:
        return events, None
    events = events[:limit]
    return events, encode_cursor(events[-1].time, events[-1].seq)


async def count(db: AsyncSession, access: Access, f: Filters, up_to: int, *, now: datetime) -> int:
    """How many events the reader may see that the filters find, numbered up to `up_to`."""
    where = [scope(access), *conditions(f, now), AuditEvent.seq <= up_to]
    query = select(func.count()).select_from(AuditEvent).where(*where)
    return (await db.execute(query)).scalar_one()


async def ascending(
    db: AsyncSession, access: Access, f: Filters, up_to: int, *, now: datetime, batch: int = EXPORT_BATCH
) -> AsyncIterator[list[AuditEvent]]:
    """The events the reader may see that the filters find, numbered up to `up_to`, oldest first, in batches. Times
    never decrease along the chain, so seq order is (time, seq) order. Each batch is expunged from the session once
    the caller has taken it, so a large export does not keep every row in memory."""
    where = [scope(access), *conditions(f, now), AuditEvent.seq <= up_to]
    after = 0
    while True:
        query = select(AuditEvent).where(*where, AuditEvent.seq > after).order_by(AuditEvent.seq).limit(batch)
        rows = list((await db.execute(query)).scalars())
        if not rows:
            return
        yield rows
        for row in rows:
            db.expunge(row)
        after = rows[-1].seq
        if len(rows) < batch:
            return


async def one(db: AsyncSession, access: Access, seq: int) -> AuditEvent:
    """The event with this number, when the reader may see it. A hidden event answers like a missing one."""
    event = (await db.execute(select(AuditEvent).where(AuditEvent.seq == seq, scope(access)))).scalar_one_or_none()
    if event is None:
        raise HTTPException(404, "not_found")
    return event


async def chain_events(db: AsyncSession, access: Access, start: AuditEvent) -> list[AuditEvent]:
    """The events the reader may see of `start`'s chain, in (time, seq) order: its alert's, the sessions a person
    sent that alert to, each session's, the events of every tool call among them, and a remote session's. Each read
    takes at most CHAIN_CAP + 1 rows; build_chain cuts the rest and says so."""
    ids = ids_of(start)
    if not ids:
        return []
    visible = scope(access)

    async def read(condition: ColumnElement[bool], limit: int = CHAIN_CAP + 1) -> list[AuditEvent]:
        query = select(AuditEvent).where(visible, condition).order_by(AuditEvent.time, AuditEvent.seq).limit(limit)
        return list((await db.execute(query)).scalars())

    session = ids.get("agent_session_id")
    if session is None and "tool_call_id" in ids:
        called = await read(
            and_(
                AuditEvent.context.contains({"tool_call_id": ids["tool_call_id"]}),
                AuditEvent.context.has_key("agent_session_id"),
            ),
            limit=1,
        )
        session = called[0].context["agent_session_id"] if called else None
    alert = ids.get("alert_id")
    if alert is None and session is not None:
        sent = await read(
            and_(_target_id("agent_session", session), AuditEvent.context.has_key("alert_id")), limit=1
        )
        alert = sent[0].context["alert_id"] if sent else None

    found = {start.seq: start}

    def keep(rows: list[AuditEvent]) -> None:
        found.update((e.seq, e) for e in rows)

    sessions: list[str] = []
    if alert is not None:
        alerted = await read(or_(_target_id("alert", alert), AuditEvent.context.contains({"alert_id": alert})))
        keep(alerted)
        # The sessions a person sent the alert to.
        sessions.extend(
            e.target_id for e in alerted if e.actor_type == "human" and e.target_type == "agent_session" and e.target_id
        )
    if session is not None:
        sessions.append(session)
    for one_session in dict.fromkeys(sessions):
        keep(
            await read(
                or_(
                    AuditEvent.context.contains({"agent_session_id": one_session}),
                    _target_id("agent_session", one_session),
                )
            )
        )
    calls = dict.fromkeys(e.context["tool_call_id"] for e in found.values() if e.context.get("tool_call_id"))
    if calls:
        keep(await read(or_(*[AuditEvent.context.contains({"tool_call_id": call}) for call in calls])))
    if "remote_session" in ids:
        keep(await read(AuditEvent.context.contains({"remote_session": ids["remote_session"]})))
    return sorted(found.values(), key=lambda e: (e.time, e.seq))[: CHAIN_CAP + 1]


def _target_id(kind: str, id: str) -> ColumnElement[bool]:
    return and_(AuditEvent.target_type == kind, AuditEvent.target_id == id)
