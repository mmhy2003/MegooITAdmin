"""One pass at a time: the knowledge base's loops run in every backend process, and a lock of the database lets one of
them work."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# The first keys of the loops' locks; 4801 and 4802 are the agent sessions'.
SUMMARIES = 4803
FACTS = 4804


@asynccontextmanager
async def one_at_a_time(sessions: async_sessionmaker[AsyncSession], key: int) -> AsyncIterator[bool]:
    """Yields whether the loop's lock was free and is taken now, on a connection of its own that holds it until the
    end."""
    async with sessions.kw["bind"].connect() as connection:
        lock = await connection.execution_options(isolation_level="AUTOCOMMIT")
        if not await lock.scalar(text("SELECT pg_try_advisory_lock(:key, 0)"), {"key": key}):
            yield False
            return
        try:
            yield True
        finally:
            await lock.execute(text("SELECT pg_advisory_unlock(:key, 0)"), {"key": key})
