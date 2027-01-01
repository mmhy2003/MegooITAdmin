"""The nightly check, due at 03:00 UTC: removes what is too old, and asks for a rebuild of the indexes that do not hold
as many documents as PostgreSQL has, or of all of them when a secret's value was set since they were built."""

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.indexer import documents
from app.indexer.rebuild import Rebuilder
from app.search.client import Meili
from app.search.indexes import INDEX_OF, INDEXES
from app.search.models import EXPANDING, SearchIndex, SearchOutbox
from app.vault.models import Secret

logger = logging.getLogger("app.indexer")
HOUR = 3  # UTC
AGAIN_AFTER = 60.0  # seconds between the two comparisons
KEEP_DONE = timedelta(days=7)


def last_due(now: datetime) -> datetime:
    """The newest 03:00 UTC that is not after `now`."""
    now = now.astimezone(UTC)
    due = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    return due if due <= now else due - timedelta(days=1)


class Nightly:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], meili: Meili, rebuilder: Rebuilder) -> None:
        self._sessions = sessions
        self._meili = meili
        self._rebuilder = rebuilder
        self._differed: tuple[datetime, list[str]] | None = None  # the first comparison of this run

    async def step(self, now: datetime) -> None:
        """A part of the check when one is due, for a turn in which the outbox and the rebuilder had nothing to do. A
        run is over once checked_at is set: one that was cut short begins again."""
        async with self._sessions() as db:
            built, checked_at, built_at = (
                await db.execute(
                    select(func.count(), func.min(SearchIndex.checked_at), func.min(SearchIndex.built_at))
                    .where(SearchIndex.name.in_(INDEXES))
                )
            ).one()
        if built < len(INDEXES) or checked_at >= last_due(now):
            return

        if self._differed is None:
            await self._clean_up(now)
            if await self._value_set_since(built_at):
                await self._rebuilder.ask("secret_changed", INDEXES)
            elif differing := await self._differing(INDEXES, now):
                self._differed = now, differing
                return
        else:
            since, names = self._differed
            if (now - since).total_seconds() < AGAIN_AFTER:
                return
            if drifted := await self._differing(names, now):
                logger.warning("The search indexes differ from PostgreSQL: %s", ", ".join(drifted))
                await self._rebuilder.ask("drift", drifted)
            self._differed = None
        async with self._sessions.begin() as db:
            await db.execute(update(SearchIndex).values(checked_at=now))

    async def _clean_up(self, now: datetime) -> None:
        """Removes audit documents past their 90 days, and outbox rows done long ago."""
        since = int(documents.audit_since(now).timestamp())
        await self._meili.wait(await self._meili.delete_where("audit", f"updated_at < {since}"))
        async with self._sessions.begin() as db:
            await db.execute(delete(SearchOutbox).where(SearchOutbox.done_at < now - KEEP_DONE))

    async def _value_set_since(self, built_at: datetime) -> bool:
        """Whether a secret got a value after the oldest index was built: a text indexed before may still hold it."""
        async with self._sessions() as db:
            return await db.scalar(select(exists(select(Secret.id).where(Secret.value_set_at > built_at))))

    async def _differing(self, names: Iterable[str], now: datetime) -> list[str]:
        """Those of the indexes that hold another number of documents than PostgreSQL has. One with a waiting row is
        left out, as its difference may only be that change."""
        differing = []
        for name in names:
            held = await self._meili.count(name)
            async with self._sessions() as db:
                # Counted before the waiting rows are read: a change that is in the count then has its row among them.
                expected = await documents.count(db, name, now)
                rows = select(SearchOutbox.entity).distinct().where(SearchOutbox.done_at.is_(None))
                waiting = set(await db.scalars(rows))
            own = {entity for entity, index in INDEX_OF.items() if index == name}
            if held != expected and not waiting & {*own, *EXPANDING}:
                differing.append(name)
        return differing
