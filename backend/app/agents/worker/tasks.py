"""The worker's loops. The pop loop offers each session ID the API pushes; the scan offers every owed turn and every
turn running here, at once and then every minute, so a lost push, a restart or a stop asked for while Valkey was down is
still answered; the sweep ends the sessions idle for too long; the heartbeat tells the healthcheck the loops run. A
database or Valkey error is logged by its class only, and the loop carries on."""

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from valkey.asyncio import Valkey
from valkey.exceptions import ValkeyError

from app.agents import queue
from app.agents.models import AgentMessage, AgentSession
from app.agents.transcript import owed_sessions_query, turn_state
from app.agents.worker import store
from app.agents.worker.runner import Runner

logger = logging.getLogger(__name__)

# The API's write lock of a session (app.agents.sessions_service): the sweep takes it, so a person's message sent while
# the sweep ends the session is either seen as owed or refused as ended.
WRITE_LOCK = 4802
RETRY = 5.0


async def pop_loop(runner: Runner, valkey: Valkey) -> None:
    while True:
        try:
            session_id = await queue.pop(valkey, 5)
        except (ValkeyError, OSError) as error:
            logger.warning("agent worker: pop failed (%s)", type(error).__name__)
            await asyncio.sleep(RETRY)
            continue
        if session_id is not None:
            await runner.offer(session_id)


async def scan_loop(runner: Runner, sessions: async_sessionmaker[AsyncSession], every: float = 60) -> None:
    while True:
        try:
            async with sessions() as db:
                owed = list(await db.scalars(owed_sessions_query()))
        except (SQLAlchemyError, OSError) as error:
            logger.warning("agent worker: scan failed (%s)", type(error).__name__)
        else:
            for session_id in dict.fromkeys([*owed, *runner.running]):
                await runner.offer(session_id)
        await asyncio.sleep(every)


async def sweep_loop(
    runner: Runner, sessions: async_sessionmaker[AsyncSession], idle_hours: int, every: float = 60
) -> None:
    while True:
        try:
            for session_id in await _idle_sessions(sessions, idle_hours):
                if session_id not in runner.running:
                    await _end_idle(sessions, session_id)
        except (SQLAlchemyError, OSError) as error:
            logger.warning("agent worker: sweep failed (%s)", type(error).__name__)
        await asyncio.sleep(every)


async def _idle_sessions(sessions: async_sessionmaker[AsyncSession], idle_hours: int) -> list[UUID]:
    """The open sessions whose newest row, or their start when they have none, is older than `idle_hours`."""
    newest = select(func.max(AgentMessage.created_at)).where(AgentMessage.session_id == AgentSession.id)
    last = func.coalesce(newest.scalar_subquery(), AgentSession.started_at)
    query = select(AgentSession.id).where(
        AgentSession.ended_at.is_(None), last < func.now() - timedelta(hours=idle_hours)
    )
    async with sessions() as db:
        return list(await db.scalars(query))


async def _end_idle(sessions: async_sessionmaker[AsyncSession], session_id: UUID) -> None:
    """Ends the session with a session_ended note, unless it ended or a turn is owed by the time its write lock is
    taken."""
    async with sessions() as db:
        lock = text("SELECT pg_advisory_xact_lock(:key, hashtext(:id))")
        await db.execute(lock, {"key": WRITE_LOCK, "id": str(session_id)})
        s = await store.read_session(db, session_id)
        if s is None or s.ended_at is not None or turn_state(await store.read_transcript(db, session_id)).owed:
            return
        await store.write_note(db, s, "session_ended", "idle", end_session=True)


async def heartbeat_loop(path: Path, every: float = 10) -> None:
    while True:
        path.touch()
        await asyncio.sleep(every)
