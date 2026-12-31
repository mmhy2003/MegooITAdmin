"""The Audit page's API: each route reads only the events the person's scope allows, and each new search is
itself recorded."""

import base64
import binascii
import shutil
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import func, select, tuple_
from starlette.background import BackgroundTask

from app.access.deps import CurrentAccess, require_owner_or_auditor
from app.agents.models import AgentMessage, AgentSession, AgentWriteUp
from app.approvals.models import Execution
from app.audit import actions, approval_stories, audited, exports, options, reading, saved_views, tree
from app.audit.events import ActorType, Result, RiskClass
from app.audit.schemas import (
    AgentSessionPage,
    AgentSessionRow,
    AuditOptions,
    ChainOut,
    EventOut,
    EventPage,
    ExportIn,
    ExportKeyOut,
    OutputOut,
    SavedViewIn,
    SavedViewOut,
    Story,
    StoryPage,
    VerifyOut,
    chain_out,
    event_out,
    story_out,
    summary_out,
)
from app.audit.searches import record_search
from app.audit.tree import Outcome
from app.auth.deps import CurrentUser
from app.auth.models import User
from app.core.db import DbSession
from app.vault import export_key

router = APIRouter(prefix="/audit", tags=["audit"])

SESSIONS_PAGE = 50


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


@router.post("/exports", dependencies=[Depends(require_owner_or_auditor), audited(actions.AUDIT_EXPORTED)])
async def create_export(
    body: ExportIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess, f: EventFilters
) -> FileResponse:
    """The events the filters find as a signed package. audit.exported holds the filters, so no search is recorded.
    The package's temporary folder goes once the answer is sent."""
    package = await exports.export(db, request, user, access, f, body)
    return FileResponse(
        package.path,
        media_type="application/zip",
        filename=package.name,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        background=BackgroundTask(shutil.rmtree, package.folder, ignore_errors=True),
    )


@router.post("/exports/verify",
             dependencies=[Depends(require_owner_or_auditor), audited(actions.AUDIT_EXPORT_VERIFIED)])
async def verify_export(request: Request, db: DbSession, user: CurrentUser) -> VerifyOut:
    """Checks the package sent as the request's body against its manifest. Each verification is recorded."""
    return await exports.verify(db, request, user)


@router.get("/export-key", dependencies=[Depends(require_owner_or_auditor)])
async def read_export_key(db: DbSession) -> ExportKeyOut:
    """The active audit export signing key's public half, which anyone may hold. Not a search: nothing is recorded."""
    key = await export_key.active_public(db)
    if key is None:
        raise HTTPException(503, "signing_unavailable")
    return ExportKeyOut(id=str(key.id), algorithm="ed25519", fingerprint=export_key.fingerprint(key.public_key),
                        public_key_pem=export_key.public_pem(key.public_key), created_at=key.created_at)


@router.get("/options")
async def read_options(db: DbSession, access: CurrentAccess) -> AuditOptions:
    """What the filter pickers offer, cut to the reader. Not a search: nothing is recorded."""
    return await options.options(db, access)


@router.get("/approvals/{tool_call_id}")
async def read_story(tool_call_id: str, db: DbSession, access: CurrentAccess) -> Story:
    return story_out(await approval_stories.story(db, access, tool_call_id))


def _session_cursor(started_at: datetime, session_id: UUID) -> str:
    return base64.urlsafe_b64encode(f"{started_at.isoformat()}|{session_id}".encode()).decode()


def _decode_session_cursor(text: str) -> tuple[datetime, UUID]:
    try:
        started_at, session_id = base64.urlsafe_b64decode(text.encode()).decode().split("|")
        parsed = datetime.fromisoformat(started_at)
        if parsed.tzinfo is None:
            raise ValueError("a cursor's time has its offset")
        return parsed, UUID(session_id)
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise HTTPException(422, "bad_cursor") from exc


@router.get("/agent-sessions", dependencies=[Depends(require_owner_or_auditor)])
async def list_agent_sessions(
    request: Request, db: DbSession, user: CurrentUser, before: str | None = None
) -> AgentSessionPage:
    """Every person's agent sessions, newest first, 50 a page, each with the tokens and the cost of its messages
    and write-ups."""
    query = select(AgentSession, User.name).join(User, User.id == AgentSession.user_id)
    if before is not None:
        query = query.where(tuple_(AgentSession.started_at, AgentSession.id) < tuple_(*_decode_session_cursor(before)))
    query = query.order_by(AgentSession.started_at.desc(), AgentSession.id.desc()).limit(SESSIONS_PAGE + 1)
    rows = (await db.execute(query)).all()
    next_before = None
    if len(rows) > SESSIONS_PAGE:
        rows = rows[:SESSIONS_PAGE]
        next_before = _session_cursor(rows[-1][0].started_at, rows[-1][0].id)

    # One under the other, not joined: a join would count each message once per write-up.
    messages, write_ups = (
        select(table.session_id, table.input_tokens, table.output_tokens, table.cost_microusd).where(
            table.session_id.in_([s.id for s, _ in rows])
        )
        for table in (AgentMessage, AgentWriteUp)
    )
    used = messages.union_all(write_ups).subquery()
    usage_query = select(
        used.c.session_id,
        func.coalesce(func.sum(used.c.input_tokens), 0),
        func.coalesce(func.sum(used.c.output_tokens), 0),
        func.sum(used.c.cost_microusd),  # NULL when every row's is
    ).group_by(used.c.session_id)
    usage = {row[0]: row[1:] for row in (await db.execute(usage_query)).all()} if rows else {}

    items = []
    for s, name in rows:
        input_tokens, output_tokens, cost = usage.get(s.id, (0, 0, None))
        items.append(
            AgentSessionRow(
                id=str(s.id),
                person={"id": str(s.user_id), "name": name},
                profile=s.profile_name,
                model=s.model,
                title=s.title,
                started_at=s.started_at,
                ended_at=s.ended_at,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_microusd=cost,
            )
        )
    await record_search(db, request, user, "agent_sessions", {}, None, len(items))
    return AgentSessionPage(items=items, next_before=next_before)


@router.get("/views")
async def list_views(db: DbSession, user: CurrentUser, access: CurrentAccess) -> list[SavedViewOut]:
    return await saved_views.list_views(db, access, user)


@router.post("/views", dependencies=[audited(actions.AUDIT_VIEW_CREATED)])
async def create_view(
    body: SavedViewIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> SavedViewOut:
    return await saved_views.create_view(db, request, user, access, body)


@router.put("/views/{view_id}", dependencies=[audited(actions.AUDIT_VIEW_UPDATED)])
async def update_view(
    view_id: UUID, body: SavedViewIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> SavedViewOut:
    return await saved_views.update_view(db, request, user, access, view_id, body)


@router.delete("/views/{view_id}", status_code=204, dependencies=[audited(actions.AUDIT_VIEW_DELETED)])
async def delete_view(
    view_id: UUID, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> Response:
    await saved_views.delete_view(db, request, user, access, view_id)
    return Response(status_code=204)
