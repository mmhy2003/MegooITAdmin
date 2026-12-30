"""Agent sessions between the routes and the tables: a person starts one, writes to it, stops its turn, ends it and
lists their own; its person, the Owner and an Auditor read it. Each write is committed before the session's ID is
pushed to the worker, so the worker never pops a turn it cannot see. No event holds a message's text."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from sqlalchemy import exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import FORBIDDEN, NOT_FOUND, deny
from app.access.permissions import Access
from app.agents import actions, evidence, live, queue
from app.agents.models import KNOWLEDGE_GIVEN, AgentMessage, AgentProfile, AgentSession, AgentWriteUp, ToolCall
from app.agents.schemas import (
    AgentSessionItem,
    AgentSessionOut,
    AgentSessionPage,
    MessageIn,
    PickableProfile,
    SessionState,
    StartIn,
    TranscriptRowOut,
    WriteUpOut,
)
from app.agents.transcript import owed_condition, totals, turn_state
from app.approvals.models import Approval
from app.audit import Target, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.inventory.models import Server
from app.kb.models import KbEntry
from app.kb.service import can_read
from app.vault import secret_scan

TITLE_LENGTH = 80
# The first key of the transaction lock that serializes a session's sends and stops; the worker's turn lock is 4801.
WRITE_LOCK = 4802
# What a reader is told of an entry the agent was given. Its text and note stay in the row: the entry's page shows them
# to those who may read it.
SAID_OF_AN_ENTRY = ("entry_id", "version", "type", "title", "state", "servers")


def may_start(access: Access) -> bool:
    """The Owner, and a person with a grant on at least one server group."""
    return access.is_owner or bool(access.groups)


async def _check_may_start(request: Request, user: User, access: Access) -> None:
    if not may_start(access):
        await deny(request, user, required="agent_sessions", status=403, detail=FORBIDDEN)


def _title(message: str) -> str:
    """The message's start, its secret-like text masked: the title is shown in lists and audit events."""
    return " ".join(secret_scan.mask(message)[0].split())[:TITLE_LENGTH]


def _scanned(message: str, allow: bool) -> dict | None:
    """The event's secret_like when the person sends secret-like text anyway, None for a message without any. Without
    the person's override, a 422 with the findings' kinds and places, never their text."""
    findings = secret_scan.scan(message)
    if not findings:
        return None
    if not allow:
        places = [{"kind": f.kind, "start": f.start, "end": f.end} for f in findings]
        raise HTTPException(422, {"reason": "secret_like", "findings": places})
    return {"overridden": True, "kinds": sorted({f.kind for f in findings}), "count": len(findings)}


def _target(session: AgentSession) -> Target:
    return Target(type="agent_session", id=str(session.id), name=session.title)


async def _rows(db: AsyncSession, session_id: UUID) -> list[AgentMessage]:
    query = select(AgentMessage).where(AgentMessage.session_id == session_id).order_by(AgentMessage.seq)
    return list((await db.scalars(query)).all())


async def _write_ups(db: AsyncSession, access: Access, session_id: UUID) -> list[WriteUpOut]:
    """The session's write-ups, oldest first. An entry the reader may not read is not named."""
    query = (
        select(AgentWriteUp, KbEntry)
        .outerjoin(KbEntry, KbEntry.id == AgentWriteUp.entry_id)
        .where(AgentWriteUp.session_id == session_id)
        .order_by(AgentWriteUp.started_at, AgentWriteUp.id)
    )
    found = []
    for write_up, entry in (await db.execute(query)).all():
        named = entry if entry is not None and can_read(access, entry) else None
        found.append(
            WriteUpOut(
                id=write_up.id,
                state=write_up.state,
                reason=write_up.reason,
                attempt=write_up.attempt,
                started_at=write_up.started_at,
                finished_at=write_up.finished_at,
                entry_id=named.id if named else None,
                entry_title=named.title if named else None,
                entry_version=write_up.entry_version,
                input_tokens=write_up.input_tokens,
                output_tokens=write_up.output_tokens,
                cost_microusd=write_up.cost_microusd,
            )
        )
    return found


def _state(rows: list[AgentMessage]):
    return turn_state([(row.seq, row.role, row.content) for row in rows])


def _without_nonce(content: dict) -> dict:
    return {key: value for key, value in content.items() if key != "nonce"}


def _given(content: dict) -> dict:
    entries = [{key: entry[key] for key in SAID_OF_AN_ENTRY} for entry in content["entries"]]
    return {"event": content["event"], "reason": content["reason"], "entries": entries}


def _content(row: AgentMessage) -> Any:
    if row.role == "system" and isinstance(row.content, dict) and row.content.get("event") == KNOWLEDGE_GIVEN:
        return _given(row.content)
    if row.role == "tool" and isinstance(row.content, dict):
        return _without_nonce(row.content)
    if row.role == "user" and isinstance(row.content, dict) and "evidence" in row.content:
        return {**row.content, "evidence": [_without_nonce(piece) for piece in row.content["evidence"]]}
    return row.content


async def _checked(
    db: AsyncSession, user: User, access: Access, body: StartIn | MessageIn
) -> tuple[dict, dict, dict[str, str] | None]:
    """The user row's content, the event's detail and the event's context of a message, checked in this order: the
    evidence's limits and rights, the scan of the person's words, then the redaction of the evidence. Every refusal
    comes before any write; the words are scanned, never redacted. The context ties the event to the alert attached, if
    any, which is what joins the alert to its chain."""
    pieces = await evidence.resolve(db, user, access, body.evidence)
    context = None
    for piece in pieces:
        if piece.alert_id is not None:
            server = await db.get(Server, piece.server_id)
            context = {"alert_id": str(piece.alert_id), "server_group_id": str(server.server_group_id)}
    secret_like = _scanned(body.message, body.allow_secret_like)
    content: dict[str, Any] = {"text": body.message.strip()}
    detail: dict[str, Any] = {}
    if pieces:
        content["evidence"], detail["evidence"] = await evidence.redact(pieces)
    if secret_like is not None:
        detail["secret_like"] = secret_like
    return content, detail, context


def _out(
    session: AgentSession, rows: list[AgentMessage], write_ups: list[WriteUpOut], after: int = 0
) -> AgentSessionOut:
    input_tokens, output_tokens, cost = totals([*rows, *write_ups])
    return AgentSessionOut(
        id=session.id,
        user_id=session.user_id,
        agent_profile_id=session.agent_profile_id,
        profile_name=session.profile_name,
        backend=session.backend,
        model=session.model,
        title=session.title,
        started_at=session.started_at,
        ended_at=session.ended_at,
        turn_in_progress=_state(rows).owed,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_microusd=cost,
        write_ups=write_ups,
        messages=[
            TranscriptRowOut(
                seq=row.seq,
                role=row.role,
                content=_content(row),
                author_id=row.author_id,
                tool_call_id=row.tool_call_id,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cost_microusd=row.cost_microusd,
                created_at=row.created_at,
            )
            for row in rows
            if row.seq > after
        ],
    )


async def _locked_session(db: AsyncSession, session_id: UUID) -> AgentSession | None:
    """Takes the session's write lock until the commit, so two sends or stops of it are serialized, then reads it."""
    lock = text("SELECT pg_advisory_xact_lock(:key, hashtext(:id))")
    await db.execute(lock, {"key": WRITE_LOCK, "id": str(session_id)})
    return await db.get(AgentSession, session_id)


async def _added(db: AsyncSession, row: AgentMessage) -> AgentMessage:
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return row


async def pickable_profiles(db: AsyncSession, request: Request, user: User, access: Access) -> list[PickableProfile]:
    await _check_may_start(request, user, access)
    query = select(AgentProfile).order_by(func.lower(AgentProfile.name), AgentProfile.id)
    return [PickableProfile(id=p.id, name=p.name, model=p.model) for p in await db.scalars(query)]


async def start(db: AsyncSession, request: Request, user: User, access: Access, body: StartIn) -> AgentSessionOut:
    await _check_may_start(request, user, access)
    profile = await db.get(AgentProfile, body.agent_profile_id)
    if profile is None:
        raise HTTPException(404, NOT_FOUND)
    content, checked, context = await _checked(db, user, access, body)
    session = AgentSession(
        id=uuid4(),
        user_id=user.id,
        agent_profile_id=profile.id,
        profile_name=profile.name,
        backend=profile.backend,
        model=profile.model,
        title=_title(body.message),
    )
    db.add(session)
    await db.flush()
    asked = AgentMessage(session_id=session.id, role="user", content=content, author_id=user.id)
    await _added(db, asked)
    await db.refresh(session)
    out = _out(session, await _rows(db, session.id), [])
    detail = {"agent_profile_id": str(profile.id), "profile": profile.name, "model": profile.model, **checked}
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.AGENT_SESSION_STARTED,
            actor_of(user),
            mfa=True,
            target=_target(session),
            detail=detail,
            context=context,
        ),
    )
    await db.commit()
    await queue.push(session.id)
    await live.changed(session.id)
    return out


def _list_state(session: AgentSession, owed: bool, waiting: bool) -> SessionState:
    if session.ended_at is not None:
        return "ended"
    if owed:
        return "waiting_approval" if waiting else "working"
    return "idle"


async def list_own(db: AsyncSession, user: User, before: datetime | None, limit: int) -> AgentSessionPage:
    """The person's own sessions, the Owner's too, the newest message first, `limit` of them before `before`."""
    newest = select(func.max(AgentMessage.created_at)).where(AgentMessage.session_id == AgentSession.id)
    last_at = func.coalesce(newest.scalar_subquery(), AgentSession.started_at)
    pending_approval = exists().where(Approval.tool_call_id == ToolCall.id, Approval.state == "pending")
    waiting = exists().where(ToolCall.session_id == AgentSession.id, ToolCall.state == "pending", pending_approval)
    query = select(
        AgentSession, last_at.label("last_at"), owed_condition(AgentSession.id).label("owed"), waiting.label("waiting")
    ).where(AgentSession.user_id == user.id)
    if before is not None:
        query = query.where(last_at < before)
    query = query.order_by(last_at.desc(), AgentSession.id.desc()).limit(limit)
    items = [
        AgentSessionItem(
            id=session.id,
            title=session.title,
            profile_name=session.profile_name,
            model=session.model,
            started_at=session.started_at,
            ended_at=session.ended_at,
            last_message_at=last,
            state=_list_state(session, owed, waiting),
        )
        for session, last, owed, waiting in (await db.execute(query)).all()
    ]
    next_before = items[-1].last_message_at if len(items) == limit else None
    return AgentSessionPage(items=items, next_before=next_before)


async def read(db: AsyncSession, access: Access, session_id: UUID, after: int) -> AgentSessionOut:
    """Its person, the Owner or an Auditor; anyone else is answered as for a session that does not exist."""
    session = await db.get(AgentSession, session_id)
    if session is None or (session.user_id != access.user_id and access.platform_role is None):
        raise HTTPException(404, NOT_FOUND)
    return _out(session, await _rows(db, session.id), await _write_ups(db, access, session.id), after)


async def send(
    db: AsyncSession, request: Request, user: User, access: Access, session_id: UUID, body: MessageIn
) -> AgentSessionOut:
    """Its person only. 409 session_ended, or turn_in_progress while the last message is still owed its turn."""
    session = await _locked_session(db, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(404, NOT_FOUND)
    if session.ended_at is not None:
        raise HTTPException(409, "session_ended")
    if _state(await _rows(db, session.id)).owed:
        raise HTTPException(409, "turn_in_progress")
    content, checked, context = await _checked(db, user, access, body)
    row = await _added(db, AgentMessage(session_id=session.id, role="user", content=content, author_id=user.id))
    out = _out(session, await _rows(db, session.id), await _write_ups(db, access, session.id))
    detail = {"seq": row.seq, **checked}
    await record(
        db,
        auth_event(
            request,
            actions.AGENT_SESSION_MESSAGE_SENT,
            actor_of(user),
            mfa=True,
            target=_target(session),
            detail=detail,
            context=context,
        ),
    )
    await db.commit()
    await queue.push(session.id)
    await live.changed(session.id)
    return out


async def stop(db: AsyncSession, request: Request, user: User, access: Access, session_id: UUID) -> AgentSessionOut:
    """Its person or the Owner asks the worker to stop the owed turn. 409 no_turn, or stop_requested when one already
    follows the person's last message."""
    session = await _locked_session(db, session_id)
    if session is None or (session.user_id != user.id and not access.is_owner):
        raise HTTPException(404, NOT_FOUND)
    state = _state(await _rows(db, session.id))
    if not state.owed:
        raise HTTPException(409, "no_turn")
    if state.stop_requested:
        raise HTTPException(409, "stop_requested")
    note = {"event": "stop_requested", "by": str(user.id)}
    await _added(db, AgentMessage(session_id=session.id, role="system", content=note))
    out = _out(session, await _rows(db, session.id), await _write_ups(db, access, session.id))
    await record(
        db, auth_event(request, actions.AGENT_SESSION_STOP_REQUESTED, actor_of(user), mfa=True, target=_target(session))
    )
    await db.commit()
    await queue.push(session.id)
    await live.changed(session.id)
    return out


async def end(db: AsyncSession, request: Request, user: User, access: Access, session_id: UUID) -> AgentSessionOut:
    """Its person ends the session, which then takes no message. 409 session_ended when it has ended, and
    turn_in_progress while it is owed its turn. Nothing is pushed, as the worker has no turn to take; the live channel
    says changed."""
    session = await _locked_session(db, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(404, NOT_FOUND)
    if session.ended_at is not None:
        raise HTTPException(409, "session_ended")
    if _state(await _rows(db, session.id)).owed:
        raise HTTPException(409, "turn_in_progress")
    note = {"event": "session_ended", "reason": "ended_by_person"}
    await _added(db, AgentMessage(session_id=session.id, role="system", content=note))
    session.ended_at = func.now()
    await db.flush()
    await db.refresh(session)
    out = _out(session, await _rows(db, session.id), await _write_ups(db, access, session.id))
    detail = {
        "reason": "ended_by_person",
        "input_tokens": out.input_tokens,
        "output_tokens": out.output_tokens,
        "cost_microusd": out.cost_microusd,
    }
    await record(
        db,
        auth_event(
            request,
            actions.AGENT_SESSION_ENDED,
            actor_of(user),
            mfa=True,
            target=_target(session),
            detail=detail,
        ),
    )
    await db.commit()
    await live.changed(session.id)
    return out
