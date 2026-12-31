"""Fixtures of the indexer's tests. This folder is a package (__init__.py), so this file is `indexer.conftest` and the
helpers' `from conftest import ...` still finds the one of the whole suite."""

import pytest
from conftest import owner_session
from sqlalchemy import text


@pytest.fixture
async def clean_search(clean_auth):
    """clean_auth, then the outbox (clean_auth's own deletes fill it), the state of the indexes and the rebuilds, which
    only the owner may empty."""
    async with owner_session() as session:
        for table in ("search_outbox", "search_indexes", "search_rebuilds"):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()
