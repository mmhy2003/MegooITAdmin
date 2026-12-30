"""The routes under /api/agent-sessions: a person picks a profile, starts a session, writes to it, stops its turn, ends
it and lists their own; its person, the Owner and an Auditor read it. The service checks who may call each route."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request

from app.access.deps import CurrentAccess
from app.agents import actions, sessions_service
from app.agents.schemas import AgentSessionOut, AgentSessionPage, MessageIn, PickableProfile, StartIn
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.db import DbSession
from app.core.routes import NoInputRoute

# NoInputRoute: a message refused by validation may hold a secret, so it never comes back.
router = APIRouter(prefix="/agent-sessions", route_class=NoInputRoute)


@router.get("")
async def list_own_sessions(
    db: DbSession,
    user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: datetime | None = None,
) -> AgentSessionPage:
    """The person's own sessions, the newest message first. Not audited: it only reads."""
    return await sessions_service.list_own(db, user, before, limit)


@router.get("/profiles")
async def list_pickable_profiles(
    request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> list[PickableProfile]:
    """The profiles a person may start a session with, by name; 403 for a person who may not start one."""
    return await sessions_service.pickable_profiles(db, request, user, access)


@router.post("", dependencies=[audited(actions.AGENT_SESSION_STARTED)])
async def start_session(
    body: StartIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> AgentSessionOut:
    return await sessions_service.start(db, request, user, access, body)


@router.get("/{session_id}")
async def read_session(
    session_id: UUID, db: DbSession, access: CurrentAccess, after: Annotated[int, Query(ge=0)] = 0
) -> AgentSessionOut:
    """The session with its rows after `after`. Not audited: it only reads."""
    return await sessions_service.read(db, access, session_id, after)


@router.post("/{session_id}/messages", dependencies=[audited(actions.AGENT_SESSION_MESSAGE_SENT)])
async def send_message(
    session_id: UUID, body: MessageIn, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> AgentSessionOut:
    return await sessions_service.send(db, request, user, access, session_id, body)


@router.post("/{session_id}/stop", dependencies=[audited(actions.AGENT_SESSION_STOP_REQUESTED)])
async def stop_turn(
    session_id: UUID, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> AgentSessionOut:
    return await sessions_service.stop(db, request, user, access, session_id)


@router.post("/{session_id}/end", dependencies=[audited(actions.AGENT_SESSION_ENDED)])
async def end_session(
    session_id: UUID, request: Request, db: DbSession, user: CurrentUser, access: CurrentAccess
) -> AgentSessionOut:
    return await sessions_service.end(db, request, user, access, session_id)
