"""Fixtures of the indexer's tests. This folder is a package (__init__.py), so this file is `indexer.conftest` and the
helpers' `from conftest import ...` still finds the one of the whole suite."""

import pytest
from conftest import owner_session
from sqlalchemy import text

from app.search.indexes import INDEXES


@pytest.fixture
async def clean_search(clean_auth):
    """clean_auth, then the outbox (clean_auth's own deletes fill it), the state of the indexes and the rebuilds, which
    only the owner may empty."""
    async with owner_session() as session:
        for table in ("search_outbox", "search_indexes", "search_rebuilds"):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()


@pytest.fixture
async def search(clean_search, vault_door, meili_master):
    """A client of the test set's Meilisearch with the indexer's key, after an empty outbox. Both keys exist, and so do
    the seven live indexes, empty and with their settings. The vault door answers as it does the backend, so a test may
    also write entries."""
    from indexer_helpers import live_indexes

    async with live_indexes(meili_master) as meili:
        yield meili


@pytest.fixture
def worker(search, indexer_sessions):
    """The outbox as the indexer works it off: with its database role and its key."""
    from app.indexer.outbox import Outbox

    return Outbox(indexer_sessions, search)


@pytest.fixture
def rebuilder(search, indexer_sessions):
    """The rebuilder as the indexer runs it: with its database role and its key."""
    from app.indexer.rebuild import Rebuilder

    return Rebuilder(indexer_sessions, search)


@pytest.fixture
async def built(rebuilder, search):
    """All seven indexes, built once and known to the indexer, and no request."""
    from approvals_helpers import as_role
    from indexer_helpers import ended

    await rebuilder.ask("first_start", INDEXES)
    await ended(rebuilder)
    await as_role("DELETE FROM search_rebuilds")
