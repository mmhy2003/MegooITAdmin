"""Shared helpers of the indexer's tests: what waits in the outbox, working it off, the rebuilds and their end, what a
search finds, the live indexes with the indexer's key, a server that documents follow, a vault door that is down, and a
document Meilisearch refuses."""

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID

from approvals_helpers import make_approval, make_tool_call
from auth_helpers import make_group, make_server, make_user
from conftest import owner_session
from kb_helpers import draft, person_author, save_as
from sqlalchemy import delete, select
from vault_door_helpers import refusing_door

from app.indexer import documents
from app.indexer.outbox import Outbox
from app.indexer.rebuild import Rebuilder
from app.kb import service
from app.search.client import Meili
from app.search.indexes import INDEXES
from app.search.keys import INDEXER, KEYS, SEARCH, value
from app.search.models import SearchOutbox, SearchRebuild
from app.vault.door import door, use_door


@asynccontextmanager
async def live_indexes(master: Meili) -> AsyncIterator[Meili]:
    """Makes both keys, unless they exist, and the seven live indexes, empty and with their settings, in a Meilisearch
    that `master` has emptied. Gives a client with the indexer's key."""
    for key in KEYS.values():
        if await master.key(key.uid) is None:
            await master.create_key(key.body())
    meili = Meili(os.environ["TEST_MEILI_URL"], value(os.environ["TEST_MEILI_MASTER_KEY"], INDEXER))
    try:
        tasks = []
        for index in INDEXES.values():
            tasks += [await meili.create_index(index.name), await meili.set_settings(index.name, index.settings())]
        for task in tasks:
            await meili.wait(task)
        yield meili
    finally:
        await meili.close()


async def outbox() -> list[tuple[str, str, bool]]:
    """The rows not done as (entity, entity_id, hide_first), in the order they were added, read as the owner."""
    query = (
        select(SearchOutbox.entity, SearchOutbox.entity_id, SearchOutbox.hide_first)
        .where(SearchOutbox.done_at.is_(None))
        .order_by(SearchOutbox.id)
    )
    async with owner_session() as session:
        return [tuple(row) for row in await session.execute(query)]


async def rows() -> list[SearchOutbox]:
    """Every row of the outbox, done or not, in the order they were added."""
    async with owner_session() as session:
        return list(await session.scalars(select(SearchOutbox).order_by(SearchOutbox.id)))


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


async def ended(rebuilder: Rebuilder) -> None:
    """Steps until there is nothing to do."""
    for _ in range(100):
        if not await rebuilder.step():
            return
    raise AssertionError("the rebuild does not end")


async def requests() -> list[SearchRebuild]:
    """The requests, the oldest first."""
    async with owner_session() as session:
        return list(await session.scalars(select(SearchRebuild).order_by(SearchRebuild.asked_at)))


async def asked() -> list[tuple[str, list[str], str]]:
    """The requests as (reason, indexes, state), the oldest first."""
    return [(request.reason, request.indexes, request.state) for request in await requests()]


async def make_linked_server() -> tuple[UUID, UUID, UUID]:
    """A server, an entry that links it and a proposal of two steps for it."""
    group = await make_group("Web")
    server = await make_server(group.id, "web-01")
    owner, _ = await make_user(enrolled=False)
    author = await person_author(owner)
    entry = (await save_as(author, service.create, group.id, "runbook", draft(server_ids=[server.id]))).entry
    call = await make_tool_call(owner.id)
    for step in (1, 2):
        await make_approval(call, server.id, "uptime", step=step, server_name="web-01")
    return server.id, entry.id, call


@contextmanager
def door_down() -> Iterator[None]:
    before = door()
    use_door(refusing_door())
    try:
        yield
    finally:
        use_door(before)


def give_bad_geo(monkeypatch, item: str) -> None:
    """Gives the item's document a `_geo` that Meilisearch refuses in an index which may be filtered by it."""
    finished = documents.finished

    async def finished_badly(drafts):
        return [{**doc, "_geo": "bad"} if doc["id"] == item else doc for doc in await finished(drafts)]

    monkeypatch.setattr(documents, "finished", finished_badly)
