"""The keys of Meilisearch do only their part (PRD §3.11). The search key, the only one the server holds, searches the
live indexes and nothing else: not an index being built, whose documents may be old, and no right to change or read
anything besides. The indexer's key may not make a key, a dump or a snapshot, each a way to everything Meilisearch
holds, nor touch an index that is not the platform's."""

import os

import pytest
from indexer_helpers import live_indexes

from app.search.client import Meili, MeiliForbidden
from app.search.indexes import INDEXES, next_name
from app.search.keys import INDEXER, SEARCH, value

DOCUMENT = {"id": "1", "title": "web-1"}
NEXT = next_name("servers")
OTHER = "other"


@pytest.fixture
async def indexer(meili_master):
    """A client with the indexer's key. The seven live indexes hold a document each, and so do one being built and one
    of another name, so nothing is refused only because it is missing."""
    async with live_indexes(meili_master) as meili:
        for name in (*INDEXES, NEXT, OTHER):
            await meili_master.wait(await meili_master.write(name, [DOCUMENT]))
        yield meili


@pytest.fixture
async def searcher(indexer):
    """A client with the search key."""
    meili = Meili(os.environ["TEST_MEILI_URL"], value(os.environ["TEST_MEILI_MASTER_KEY"], SEARCH))
    yield meili
    await meili.close()


@pytest.mark.parametrize("name", INDEXES)
async def test_the_search_key_searches_each_live_index(searcher, name):
    assert [hit["title"] for hit in (await searcher.search(name, "web"))["hits"]] == ["web-1"]


SEARCH_MAY_NOT = {
    "search an index being built": lambda meili: meili.search(NEXT, "web"),
    "search an index of another name": lambda meili: meili.search(OTHER, "web"),
    "write": lambda meili: meili.write("servers", [DOCUMENT]),
    "delete": lambda meili: meili.delete("servers", ["1"]),
    "delete by filter": lambda meili: meili.delete_where("servers", 'type = "server"'),
    "delete an index": lambda meili: meili.delete_index("servers"),
    "read documents": lambda meili: meili._ask("GET", "/indexes/servers/documents"),
    "change settings": lambda meili: meili.set_settings("servers", INDEXES["servers"].settings()),
    "read settings": lambda meili: meili._ask("GET", "/indexes/servers/settings"),
    "list keys": lambda meili: meili._ask("GET", "/keys"),
    "read a key": lambda meili: meili.key(INDEXER.uid),
    "make a key": lambda meili: meili.create_key(INDEXER.body()),
    "read an index's stats": lambda meili: meili.count("servers"),
    "read all stats": lambda meili: meili._ask("GET", "/stats"),
    "list tasks": lambda meili: meili._ask("GET", "/tasks"),
}
INDEXER_MAY_NOT = {
    "list keys": lambda meili: meili._ask("GET", "/keys"),
    "read a key": lambda meili: meili.key(SEARCH.uid),
    "make a key": lambda meili: meili.create_key({**SEARCH.body(), "actions": ["*"], "indexes": ["*"]}),
    "delete a key": lambda meili: meili.delete_key(SEARCH.uid),
    "make a dump": lambda meili: meili._ask("POST", "/dumps"),
    "make a snapshot": lambda meili: meili._ask("POST", "/snapshots"),
    "read an index of another name": lambda meili: meili.index(OTHER),
    "make an index of another name": lambda meili: meili.create_index("another"),
    "write in an index of another name": lambda meili: meili.write(OTHER, [DOCUMENT]),
    "delete an index of another name": lambda meili: meili.delete_index(OTHER),
}


@pytest.mark.parametrize("what", SEARCH_MAY_NOT)
async def test_the_search_key_may_do_nothing_else(searcher, what):
    with pytest.raises(MeiliForbidden):
        await SEARCH_MAY_NOT[what](searcher)


@pytest.mark.parametrize("what", INDEXER_MAY_NOT)
async def test_the_indexer_key_may_not_go_beyond_its_indexes(indexer, what):
    with pytest.raises(MeiliForbidden):
        await INDEXER_MAY_NOT[what](indexer)
