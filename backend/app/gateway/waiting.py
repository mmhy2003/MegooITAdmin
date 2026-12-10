"""A waiting proposal: its live approvals (every row but those an edit replaced) are read every second until people
decided it, it expired, or its caller went away. A rejection carries the person's reason and name; an approval
edited before it was approved names who edited it."""

import asyncio
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import func

from app.approvals.models import Approval
from app.auth.models import User

INTERVAL_SECONDS = 1.0


@dataclass(frozen=True)
class LiveApproval:
    id: UUID
    step: int
    server_id: UUID | None
    command: str
    edited_by: str | None  # the name of the person who edited its command, if one did


@dataclass(frozen=True)
class Approved:
    rows: tuple[LiveApproval, ...]


@dataclass(frozen=True)
class Rejected:
    reason: str
    by_name: str | None


@dataclass(frozen=True)
class Expired:
    pass


@dataclass(frozen=True)
class Gone:
    pass


Decision = Approved | Rejected | Expired | Gone


async def _name(db: AsyncSession, user_id: UUID | None) -> str | None:
    if user_id is None:
        return None
    return await db.scalar(select(User.name).where(User.id == user_id))


async def _decision(db: AsyncSession, tool_call_id: UUID) -> Decision | None:
    """The proposal's decision now, or None while it waits."""
    rows = (
        await db.execute(
            select(Approval, Approval.expires_at <= func.now()).where(
                Approval.tool_call_id == tool_call_id, Approval.state != "replaced"
            )
        )
    ).all()
    for row, _ in rows:
        if row.state == "rejected":
            return Rejected(row.reason or "", await _name(db, row.rejected_by_id))
    if any(row.state == "expired" or (row.state == "pending" and past) for row, past in rows):
        return Expired()
    if rows and all(row.state == "approved" for row, _ in rows):
        return Approved(
            tuple(
                [
                    LiveApproval(row.id, row.step, row.server_id, row.command, await _name(db, row.edited_by_id))
                    for row, _ in rows
                ]
            )
        )
    return None


async def wait(
    sessions: async_sessionmaker[AsyncSession],
    tool_call_id: UUID,
    caller_gone: asyncio.Event,
    interval: float = INTERVAL_SECONDS,
) -> Decision:
    """Reads the proposal's live approvals every `interval` seconds until it is decided, or until its caller went
    away while it still waited."""
    while True:
        async with sessions() as db:
            decision = await _decision(db, tool_call_id)
        if decision is not None:
            return decision
        if caller_gone.is_set():
            return Gone()
        try:
            await asyncio.wait_for(caller_gone.wait(), interval)
        except TimeoutError:
            pass
