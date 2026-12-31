"""One pass at a time: the knowledge base's loops run in every backend process, and a lock of the database lets one of
them work. The indexer's process takes a lock of its own the same way, for as long as it runs."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

# The first keys of the loops' locks; 4801 and 4802 are the agent sessions'.
SUMMARIES = 4803
FACTS = 4804
INDEXER = 4805


@asynccontextmanager
async def one_at_a_time(sessions: async_sessionmaker[AsyncSession], key: int) -> AsyncIterator[AsyncConnection | None]:
    """Takes the loop's lock on a connection of its own, which holds it until the end, and yields that connection: once
    it is lost, so is the lock. Yields None when the lock was not free."""
    async with sessions.kw["bind"].connect() as connection:
        lock = await connection.execution_options(isolation_level="AUTOCOMMIT")
        if not await lock.scalar(text("SELECT pg_try_advisory_lock(:key, 0)"), {"key": key}):
            yield None
            return
        try:
            yield lock
        finally:
            await lock.execute(text("SELECT pg_advisory_unlock(:key, 0)"), {"key": key})
