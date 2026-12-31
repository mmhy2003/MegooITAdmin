"""Shared helpers of the indexer's tests: what waits in the outbox."""

from conftest import owner_session
from sqlalchemy import delete, select

from app.search.models import SearchOutbox


async def outbox() -> list[tuple[str, str, bool]]:
    """The rows not done as (entity, entity_id, hide_first), in the order they were added, read as the owner."""
    query = (
        select(SearchOutbox.entity, SearchOutbox.entity_id, SearchOutbox.hide_first)
        .where(SearchOutbox.done_at.is_(None))
        .order_by(SearchOutbox.id)
    )
    async with owner_session() as session:
        return [tuple(row) for row in await session.execute(query)]


async def forget_outbox() -> None:
    """Deletes every row of the outbox, done or not, as the owner."""
    async with owner_session() as session:
        await session.execute(delete(SearchOutbox))
        await session.commit()
