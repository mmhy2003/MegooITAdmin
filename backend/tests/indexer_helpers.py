"""Shared helpers of the indexer's tests: what waits in the outbox, working it off, and what a search finds."""

import os

from conftest import owner_session
from sqlalchemy import delete, select

from app.indexer.outbox import Outbox
from app.search.client import Meili
from app.search.keys import SEARCH, value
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


async def drained(worker: Outbox, beside: frozenset[str] = frozenset()) -> None:
    """Works the outbox off: drains until no row is due."""
    while await worker.drain(beside):
        pass


async def found(index: str, q: str) -> set[str]:
    """The IDs of the documents that hold every word of `q`, all of the index's with an empty one, searched with the
    search key."""
    meili = Meili(os.environ["TEST_MEILI_URL"], value(os.environ["TEST_MEILI_MASTER_KEY"], SEARCH))
    try:
        answer = await meili.search(index, q, limit=1000, matchingStrategy="all")
        return {hit["id"] for hit in answer["hits"]}
    finally:
        await meili.close()
