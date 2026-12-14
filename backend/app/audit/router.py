"""The Audit page's API: each route reads only the events the person's scope allows, and each new search is
itself recorded."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.access.deps import CurrentAccess
from app.approvals.models import Execution
from app.audit import approval_stories, reading, tree
from app.audit.events import ActorType, Result, RiskClass
from app.audit.schemas import (
    ChainOut,
    EventOut,
    EventPage,
    OutputOut,
    Story,
    StoryPage,
    chain_out,
    event_out,
    story_out,
    summary_out,
)
from app.audit.searches import record_search
from app.audit.tree import Outcome
from app.auth.deps import CurrentUser
from app.core.db import DbSession

router = APIRouter(prefix="/audit", tags=["audit"])


def filters_of(
    range_: Annotated[str, Query(alias="range")] = "7d",
    since: datetime | None = None,
    until: datetime | None = None,
    q: str | None = None,
    actor_type: ActorType | None = None,
    actor: str | None = None,
    for_: Annotated[UUID | None, Query(alias="for")] = None,
    person: UUID | None = None,
    category: str | None = None,
    action: str | None = None,
    server: UUID | None = None,
    group: UUID | None = None,
    tag: str | None = None,
    result: Result | None = None,
    risk: RiskClass | None = None,
    session: UUID | None = None,
    ip: str | None = None,
) -> reading.Filters:
    """The filters of the query string; Filters checks the values the query types do not."""
    try:
        return reading.Filters.model_validate(
            {
                "range": range_,
                "since": since,
                "until": until,
                "q": q,
                "actor_type": actor_type,
                "actor": actor,
                "for": for_,
                "person": person,
                "category": category,
                "action": action,
                "server": server,
                "group": group,
                "tag": tag,
                "result": result,
                "risk": risk,
                "session": session,
                "ip": ip,
            }
        )
    except ValidationError as exc:
        raise RequestValidationError(
            [{**error, "loc": ("query", *error["loc"])} for error in exc.errors(include_input=False)]
        ) from None


EventFilters = Annotated[reading.Filters, Depends(filters_of)]


def searched_filters(f: reading.Filters) -> dict:
    """The filters a search is recorded with: those set, without the search text, which is recorded apart."""
    filters = f.model_dump(by_alias=True, exclude_none=True, mode="json")
    filters.pop("q", None)
    return filters


@router.get("/events")
async def list_events(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    access: CurrentAccess,
    f: EventFilters,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: str | None = None,
) -> EventPage:
    events, next_before = await reading.page(db, access, f, limit=limit, before=before)
    await record_search(db, request, user, "events", searched_filters(f), f.q, len(events))
    return EventPage(items=[event_out(e) for e in events], next_before=next_before)


@router.get("/events/{seq}")
async def read_event(seq: int, db: DbSession, access: CurrentAccess) -> EventOut:
    return event_out(await reading.one(db, access, seq))


@router.get("/events/{seq}/output")
async def read_output(seq: int, db: DbSession, access: CurrentAccess) -> OutputOut:
    event = await reading.one(db, access, seq)
    execution_id = event.context.get("execution_id")
    execution = None
    if execution_id is not None:
        try:
            execution = await db.get(Execution, UUID(execution_id))
        except ValueError:
            pass  # not an ID: no execution
    if execution is None:
        raise HTTPException(404, "not_found")
    return OutputOut(output=execution.output, truncated=bool(execution.truncated), exit_status=execution.exit_status)


@router.get("/chain")
async def read_chain(request: Request, event: int, db: DbSession, user: CurrentUser, access: CurrentAccess) -> ChainOut:
    """Everything that came from the event, as the tree of its top ancestor, cut by the reader's scope."""
    start = await reading.one(db, access, event)
    chain = tree.build_chain(await reading.chain_events(db, access, start), start)
    await record_search(db, request, user, "chain", {"event": event}, None, chain.count)
    return chain_out(chain)


@router.get("/approvals")
async def list_stories(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    access: CurrentAccess,
    f: EventFilters,
    outcome: Outcome | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: str | None = None,
) -> StoryPage:
    """The proposals the filters find, newest first, each with the summary of its story."""
    folded, next_before = await approval_stories.stories(db, access, f, outcome, limit=limit, before=before)
    filters = searched_filters(f) | ({"outcome": outcome} if outcome is not None else {})
    await record_search(db, request, user, "approvals", filters, f.q, len(folded))
    return StoryPage(items=[summary_out(s) for s in folded], next_before=next_before)


@router.get("/approvals/{tool_call_id}")
async def read_story(tool_call_id: str, db: DbSession, access: CurrentAccess) -> Story:
    return story_out(await approval_stories.story(db, access, tool_call_id))
