"""The re-seal (MITA-44): a task of the backend's lifespan that rewrites, once, every old blob (a value encrypted under a
key derived from AUTH_SECRET_KEY, before the vault held it) as a sealed blob in the same column.

It waits until a master key is registered, then takes each column's old blobs in batches, each row locked while it is
rewritten. An old blob that does not open is counted and left as it is. A pass that changed or left anything writes one
vault.resealed event. Without AUTH_SECRET_KEY it changes nothing and logs how many values wait for the key. Either
way, once the pass has ended the vault door's answer not_resealed means the value is lost, not that the vault is not
ready (door.mark_resealed). Nothing here logs or records a value."""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import Actor, Event, record
from app.auth.models import User
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.desktop.models import DesktopAccount
from app.notify.models import NotificationChannel, NotificationEmail
from app.remote.models import RemoteSession
from app.vault import door, keys, legacy
from app.vault.crypto import BLOB_MARKER
from app.vault.sealing import EMAIL_ROW, seal_value

logger = logging.getLogger(__name__)

RESEALED = "vault.resealed"
ACTOR = Actor.system("backend")
POLL = 5.0
BATCH = 100


class Column(NamedTuple):
    purpose: str
    model: Any
    name: str


COLUMNS = (
    Column("desktop-password", DesktopAccount, "password"),
    Column("channel-secret", NotificationChannel, "secret"),
    Column("email-password", NotificationEmail, "password"),
    Column("recording-key", RemoteSession, "recording_key"),
    Column("totp-secret", User, "totp_secret"),
    Column("totp-secret", User, "totp_pending_secret"),
)
PURPOSES = tuple(dict.fromkeys(column.purpose for column in COLUMNS))


def _zeros() -> dict[str, int]:
    return dict.fromkeys(PURPOSES, 0)


@dataclass
class Counts:
    """Per purpose: how many old blobs were re-sealed, and how many were left because they do not open."""

    resealed: dict[str, int] = field(default_factory=_zeros)
    unreadable: dict[str, int] = field(default_factory=_zeros)

    def any(self) -> bool:
        return any(self.resealed.values()) or any(self.unreadable.values())


def _open_old(purpose: str, row_id: Any, blob: bytes) -> bytes:
    """The value of an old blob, as its old module encrypted it. Raises legacy.LegacyUndecryptable."""
    if purpose == "desktop-password":
        return legacy.open_desktop_password(blob, row_id).encode()
    if purpose == "channel-secret":
        return legacy.open_channel_secret(blob, row_id.bytes).encode()
    if purpose == "email-password":
        return legacy.open_channel_secret(blob, EMAIL_ROW.encode()).encode()
    if purpose == "recording-key":
        return legacy.open_recording_key(blob, row_id)
    return legacy.open_totp_secret(blob, row_id).encode()


def _bound_to(purpose: str, row_id: Any) -> Any:
    return EMAIL_ROW if purpose == "email-password" else row_id


def _is_old(column: Column):
    value = getattr(column.model, column.name)
    return value.is_not(None) & (func.substring(value, 1, len(BLOB_MARKER)) != BLOB_MARKER)


async def _count_old(session: AsyncSession) -> int:
    total = 0
    for column in COLUMNS:
        total += await session.scalar(select(func.count()).select_from(column.model).where(_is_old(column)))
    return total


async def _reseal_column(sessions: async_sessionmaker[AsyncSession], column: Column, counts: Counts, batch: int) -> None:
    model, value = column.model, getattr(column.model, column.name)
    left: set[Any] = set()
    while True:
        query = select(model.id).where(_is_old(column)).order_by(model.id).limit(batch)
        if left:
            query = query.where(model.id.not_in(left))
        async with sessions() as session:
            ids = list((await session.scalars(query)).all())
            if not ids:
                return
            for row_id in ids:
                # Locked while it is rewritten: a value saved meanwhile is a sealed blob already, and is left.
                blob = await session.scalar(select(value).where(model.id == row_id).with_for_update())
                if blob is None or blob[: len(BLOB_MARKER)] == BLOB_MARKER:
                    continue
                try:
                    plain = _open_old(column.purpose, row_id, blob)
                except legacy.LegacyUndecryptable:
                    counts.unreadable[column.purpose] += 1
                    left.add(row_id)
                    continue
                sealed = await seal_value(session, column.purpose, _bound_to(column.purpose, row_id), plain)
                await session.execute(update(model).where(model.id == row_id).values({value: sealed}))
                counts.resealed[column.purpose] += 1
            await session.commit()


async def reseal_pass(
    sessions: async_sessionmaker[AsyncSession] = SessionLocal, *, batch: int = BATCH
) -> Counts | None:
    """One pass over the six columns. None when no master key is registered yet, so nothing can be sealed."""
    async with sessions() as session:
        if await keys.active_key(session) is None:
            return None
        if get_settings().auth_secret_key is None:
            waiting = await _count_old(session)
            if waiting:
                logger.warning("%d values wait for AUTH_SECRET_KEY to be re-sealed", waiting)
            return Counts()
    counts = Counts()
    for column in COLUMNS:
        await _reseal_column(sessions, column, counts, batch)
    if counts.any():
        logger.info("Re-sealed old values: %s; left unreadable: %s", counts.resealed, counts.unreadable)
        async with sessions() as session:
            await record(
                session,
                Event(
                    action=RESEALED,
                    actor=ACTOR,
                    result_detail={"resealed": counts.resealed, "unreadable": counts.unreadable},
                ),
            )
            await session.commit()
    return counts


async def run(sessions: async_sessionmaker[AsyncSession] = SessionLocal, *, poll: float = POLL) -> Counts:
    """Waits until a master key is registered, looking every `poll` seconds, runs one pass and marks the vault door's
    answers as resealed. A pass that fails is logged and tried again after `poll` seconds."""
    while True:
        try:
            counts = await reseal_pass(sessions)
        except Exception:
            logger.exception("The re-seal of the old values failed: it is tried again")
            counts = None
        if counts is not None:
            door.mark_resealed()
            return counts
        await asyncio.sleep(poll)
