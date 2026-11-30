"""The retention of terminal recordings. The sweeper deletes the recordings of ended sessions that are past their
group's recording_days, counted from ended_at, at start-up and hourly. A session whose group no longer exists keeps its
recording DEFAULT_DAYS. Each deletion is one transaction: the pieces, the key and its
remote_session.recording_deleted event."""

import asyncio
import logging
from uuid import UUID

from sqlalchemy import delete, func, select, update

from app.audit import Event, Target, record
from app.auth import clock
from app.core.db import SessionLocal
from app.inventory.models import ServerGroup
from app.remote import sessions
from app.remote.actions import REMOTE_SESSION_RECORDING_DELETED
from app.remote.models import RecordingChunk, RemoteSession

logger = logging.getLogger(__name__)

SWEEP_EVERY = 3600.0
DEFAULT_DAYS = 90


def _id(server_id: UUID | None) -> str | None:
    return None if server_id is None else str(server_id)


async def sweep() -> int:
    """Deletes every recording past its group's retention. Returns how many it deleted."""
    now = clock.now()
    days = func.coalesce(ServerGroup.session_recording_days, DEFAULT_DAYS)
    query = (
        select(
            RemoteSession.id,
            RemoteSession.server_id,
            RemoteSession.server_name,
            RemoteSession.server_group_id,
            RemoteSession.recording_bytes,
            days.label("days"),
        )
        .outerjoin(ServerGroup, ServerGroup.id == RemoteSession.server_group_id)
        .where(
            RemoteSession.ended_at.is_not(None),
            RemoteSession.recording_key.is_not(None),
            RemoteSession.ended_at + func.make_interval(0, 0, 0, days) <= now,
        )
        .order_by(RemoteSession.ended_at)
    )
    async with SessionLocal() as db:
        candidates = (await db.execute(query)).all()
    deleted = 0
    for candidate in candidates:
        async with SessionLocal() as db:
            await db.execute(delete(RecordingChunk).where(RecordingChunk.session_id == candidate.id))
            cleared = await db.scalar(
                update(RemoteSession)
                .where(RemoteSession.id == candidate.id, RemoteSession.recording_key.is_not(None))
                .values(recording_key=None, recording_deleted_at=now)
                .returning(RemoteSession.id)
            )
            if cleared is None:
                # Another sweeper deleted it first.
                await db.rollback()
                continue
            event = Event(
                action=REMOTE_SESSION_RECORDING_DELETED,
                actor=sessions.SYSTEM,
                target=Target(type="server", id=_id(candidate.server_id), name=candidate.server_name),
                context={"server_group_id": str(candidate.server_group_id), "remote_session": str(candidate.id)},
                result_detail={"recording_days": candidate.days, "recording_bytes": candidate.recording_bytes},
            )
            # record() last: it holds the audit chain lock until the commit.
            await record(db, event)
            await db.commit()
            deleted += 1
    return deleted


class Sweeper:
    async def run(self) -> None:
        """Sweeps, then again every SWEEP_EVERY seconds, until it is cancelled. A failed sweep is logged and retried
        at the next one."""
        while True:
            try:
                await sweep()
            except Exception:
                logger.exception("Could not delete the recordings past their retention")
            await asyncio.sleep(SWEEP_EVERY)
