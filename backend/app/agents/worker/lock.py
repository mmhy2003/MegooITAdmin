"""A session's turn lock: the worker that holds it runs the session's turn or its write-up, and no other does."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# The first key of a session's turn lock; the API's write lock is 4802.
LOCK_CLASS = 4801


@asynccontextmanager
async def turn_lock(sessions: async_sessionmaker[AsyncSession], session_id: UUID) -> AsyncIterator[bool]:
    """Yields whether the session's turn lock was free and is taken now, on a connection of its own that holds it
    until the end."""
    key = {"key": LOCK_CLASS, "id": str(session_id)}
    async with sessions.kw["bind"].connect() as connection:
        lock = await connection.execution_options(isolation_level="AUTOCOMMIT")
        if not await lock.scalar(text("SELECT pg_try_advisory_lock(:key, hashtext(:id))"), key):
            yield False
            return
        try:
            yield True
        finally:
            await lock.execute(text("SELECT pg_advisory_unlock(:key, hashtext(:id))"), key)
