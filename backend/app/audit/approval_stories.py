"""The Approvals view: a page of proposals, each folded from its events into a summary, and one proposal's story.

Built from events, not from the tool_calls and approvals tables: a story shares the Timeline's filters and scope, and
outlives what it describes. Every read, the outcome filter's included, sees only the events the reader may see."""

from typing import Any

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, exists, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.access.permissions import Access
from app.audit import reading
from app.audit.models import AuditEvent
from app.audit.tree import Outcome, fold_story

REQUESTED = "approval.requested"
EXPIRED = "approval.expired"
# The events after which a proposal has ended: its tool call's outcome, or its expiry.
_ENDS = ("tool_call.run", "tool_call.failed", "tool_call.rejected", EXPIRED)


def outcome_condition(outcome: Outcome, access: Access) -> ColumnElement[bool]:
    """On an approval.requested event: its proposal ended with `outcome`, judged by the events the reader may see,
    in outcome_of's order (an expiry, then a run, then a failure, then a rejection)."""
    later = aliased(AuditEvent)
    call = func.jsonb_build_object("tool_call_id", AuditEvent.context["tool_call_id"].astext)

    def has(action: str, *extra: ColumnElement[bool]) -> ColumnElement[bool]:
        return exists(
            select(1).where(
                later.action == action, later.context.op("@>")(call), reading.scope(access, later), *extra
            )
        )

    # ->> gives NULL both for a JSON null and for a missing key.
    failed_at = later.result_detail["failed_at"].astext
    expired = has(EXPIRED)
    run = has("tool_call.run")
    failed = has("tool_call.failed")
    conditions = {
        "expired": expired,
        "ran": and_(~expired, has("tool_call.run", failed_at.is_(None))),
        "failed": and_(~expired, or_(has("tool_call.run", failed_at.is_not(None)), and_(~run, failed))),
        "rejected": and_(~expired, ~run, ~failed, has("tool_call.rejected")),
        "waiting": and_(~expired, ~run, ~failed, ~has("tool_call.rejected")),
    }
    return conditions[outcome]


async def _calls(db: AsyncSession, access: Access, ids: list[str]) -> dict[str, list[AuditEvent]]:
    """The events the reader may see of each tool call, in (time, seq) order."""
    if not ids:
        return {}
    query = (
        select(AuditEvent)
        .where(reading.scope(access), or_(*[AuditEvent.context.contains({"tool_call_id": id}) for id in ids]))
        .order_by(AuditEvent.time, AuditEvent.seq)
    )
    found: dict[str, list[AuditEvent]] = {id: [] for id in ids}
    for e in (await db.execute(query)).scalars():
        found[e.context["tool_call_id"]].append(e)
    return found


async def _after(db: AsyncSession, access: Access, events: list[AuditEvent]) -> list[AuditEvent]:
    """The agent's first event in its session after the proposal ended, when it has ended and the reader may see
    it."""
    session = next((e.context.get("agent_session_id") for e in events if e.context.get("agent_session_id")), None)
    end = next((e for e in reversed(events) if e.action in _ENDS), None)
    if session is None or end is None:
        return []
    query = (
        select(AuditEvent)
        .where(
            reading.scope(access),
            AuditEvent.actor_type == "agent",
            AuditEvent.context.contains({"agent_session_id": session}),
            tuple_(AuditEvent.time, AuditEvent.seq) > tuple_(end.time, end.seq),
        )
        .order_by(AuditEvent.time, AuditEvent.seq)
        .limit(1)
    )
    return list((await db.execute(query)).scalars())


async def stories(
    db: AsyncSession,
    access: Access,
    f: reading.Filters,
    outcome: Outcome | None = None,
    *,
    limit: int = 50,
    before: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """A page of proposals the filters find, newest first, each folded into its story; and the next page's
    cursor."""
    extra = [AuditEvent.action == REQUESTED, AuditEvent.context.has_key("tool_call_id")]
    if outcome is not None:
        extra.append(outcome_condition(outcome, access))
    requested, next_before = await reading.page(db, access, f, limit=limit, before=before, extra=extra)
    calls = await _calls(db, access, list(dict.fromkeys(e.context["tool_call_id"] for e in requested)))
    folded = []
    for e in requested:
        events = calls[e.context["tool_call_id"]]
        folded.append(fold_story(events, await _after(db, access, events)))
    return folded, next_before


async def story(db: AsyncSession, access: Access, tool_call_id: str) -> dict[str, Any]:
    """One proposal's story. A proposal whose approval.requested the reader may not see answers like a missing
    one."""
    events = (await _calls(db, access, [tool_call_id]))[tool_call_id]
    if not any(e.action == REQUESTED for e in events):
        raise HTTPException(404, "not_found")
    return fold_story(events, await _after(db, access, events))
