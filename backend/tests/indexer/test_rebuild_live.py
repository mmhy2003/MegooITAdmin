"""What the indexer finds at its start: indexes that are missing, were built with other settings or are not the ones it
built, and a rebuild that a crash cut short. And a rebuild while people search and servers change."""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from approvals_helpers import as_role
from auth_helpers import make_group, make_server
from indexer_helpers import drained, ended, forget_outbox, found, requests

from app.indexer import documents, rebuild
from app.indexer.rebuild import Rebuilder
from app.search.client import Meili
from app.search.indexes import INDEXES
from app.search.keys import SEARCH, value


async def asked() -> list[tuple[str, list[str], str]]:
    return [(request.reason, request.indexes, request.state) for request in await requests()]


@pytest.fixture
async def reader():
    """A client with the search key, as the backend holds it."""
    meili = Meili(os.environ["TEST_MEILI_URL"], value(os.environ["TEST_MEILI_MASTER_KEY"], SEARCH))
    yield meili
    await meili.close()


@pytest.fixture
async def built(rebuilder, search):
    """All seven indexes, built once and known to the indexer, and no request."""
    await rebuilder.ask("first_start", INDEXES)
    await ended(rebuilder)
    await as_role("DELETE FROM search_rebuilds")


async def test_an_empty_meilisearch_gets_its_indexes_and_one_request(rebuilder, search, meili_master):
    for name in INDEXES:
        await search.wait(await search.delete_index(name))

    await rebuilder.check()

    for name, index in INDEXES.items():
        assert (await search.index(name))["primaryKey"] == "id"
        stored = await meili_master._ask("GET", f"/indexes/{name}/settings")
        assert {setting: stored[setting] for setting in index.settings()} == index.settings()
    assert await asked() == [("first_start", list(INDEXES), "waiting")]

    await rebuilder.check()

    assert await asked() == [("first_start", list(INDEXES), "waiting")]


async def test_a_live_index_is_left_as_it_is(rebuilder, search):
    before = await search.index("servers")
    await search.wait(await search.write("servers", [{"id": "one", "title": "one"}]))

    await rebuilder.ensure_live()

    assert (await search.index("servers"))["createdAt"] == before["createdAt"]
    assert await found("servers", "") == {"one"}


async def test_indexes_as_they_were_built_need_nothing(built, rebuilder):
    await rebuilder.check()

    assert await asked() == []


async def test_a_raised_version_asks_for_that_index_alone(built, rebuilder, monkeypatch):
    monkeypatch.setitem(INDEXES, "kb", replace(INDEXES["kb"], version=INDEXES["kb"].version + 1))

    await rebuilder.check()
    await rebuilder.check()

    assert await asked() == [("settings_changed", ["kb"], "waiting")]

    await ended(rebuilder)
    await rebuilder.check()

    assert await asked() == [("settings_changed", ["kb"], "done")]


async def test_an_index_that_is_not_the_one_built_has_drifted(built, rebuilder, search):
    """One is gone, as after a wiped volume, and one was made again by somebody else."""
    group = str((await make_group("Web")).id)
    for name in ("servers", "users"):
        await search.wait(await search.delete_index(name))
    await search.wait(await search.create_index("users"))

    await rebuilder.check()
    await rebuilder.check()

    assert await asked() == [("drift", ["servers", "users"], "waiting")]

    await ended(rebuilder)
    await rebuilder.check()

    assert await asked() == [("drift", ["servers", "users"], "done")]
    assert await found("servers", "") == {group}


async def test_an_interrupted_rebuild_starts_again_and_ends_well(rebuilder, search, indexer_sessions, monkeypatch):
    monkeypatch.setattr(rebuild, "PAGE", 2)
    group = await make_group("Web")
    servers = sorted([str((await make_server(group.id, f"web-0{n}")).id) for n in range(5)])
    await rebuilder.check()
    for _ in range(3):  # prepares the indexes, then writes two pages
        assert await rebuilder.step()
    [request] = await requests()
    assert (request.state, request.progress["servers"]) == ("running", [4, 6])
    # Gone while no indexer runs. The build that was cut short had written it.
    await as_role("DELETE FROM servers WHERE id = CAST(:id AS uuid)", {"id": servers[0]})
    await forget_outbox()

    after = Rebuilder(indexer_sessions, search)
    await after.resume()

    [request] = await requests()
    assert (request.state, request.started_at, request.progress) == ("waiting", None, {})
    await after.check()
    assert len(await requests()) == 1

    await ended(after)

    [request] = await requests()
    assert (request.state, request.error, request.progress["servers"]) == ("done", None, [5, 5])
    assert await found("servers", "") == {str(group.id), *servers[1:]}


async def test_only_a_running_request_is_resumed(built, rebuilder):
    await rebuilder.ask("drift", ["servers"])
    await ended(rebuilder)
    await as_role(
        "INSERT INTO search_rebuilds (asked_by, reason, indexes, state, error)"
        " VALUES ('cli', 'command', ARRAY['kb'], 'failed', 'unreachable')"
    )

    await rebuilder.resume()

    assert await asked() == [("drift", ["servers"], "done"), ("command", ["kb"], "failed")]


async def _servers_index_from_postgresql(sessions) -> dict[str, dict]:
    """The documents the servers index should hold, by ID."""
    now, docs = datetime.now(UTC), []
    async with sessions() as db:
        for entity in ("server", "server_group"):
            ids = await documents.page(db, entity, None, 1000, now)
            docs += await documents.finished(list((await documents.build(db, entity, ids, now)).values()))
    return {doc["id"]: doc for doc in docs}


async def test_searches_during_a_rebuild_never_fail_or_come_back_empty_and_no_change_is_lost(
    rebuilder, worker, search, reader, indexer_sessions, monkeypatch
):
    monkeypatch.setattr(rebuild, "PAGE", 5)
    web, other = await make_group("Web"), await make_group("Database")
    # In the order the rebuild copies them.
    servers = sorted([(await make_server(web.id, f"web-{n:02}")).id for n in range(60)])
    changes = (
        "UPDATE servers SET name = 'renamed-' || name WHERE id = :id",
        "UPDATE servers SET server_group_id = :other WHERE id = :id",
        "DELETE FROM servers WHERE id = :id",
    )
    await drained(worker)
    old = (await search.index("servers"))["createdAt"]

    # The middle ones never change, so every search has to find them.
    steady = {str(server) for server in servers[20:40]}
    searches, problems, stop = 0, [], asyncio.Event()

    async def search_on() -> None:
        nonlocal searches
        while not stop.is_set():
            try:
                # The filter needs the settings: an index without them refuses it.
                answer = await reader.search("servers", "", filter='type = "server"', limit=1000)
                missing = steady - {hit["id"] for hit in answer["hits"]}
                if missing:
                    problems.append(f"{len(missing)} of {len(steady)} missing")
            except Exception as error:
                problems.append(repr(error))
            searches += 1

    searching = asyncio.create_task(search_on())
    steps = 0
    try:
        await rebuilder.ask("drift", ["servers"])
        while await rebuilder.step():
            # One that is copied already and one that is not yet: the first of the list and the last of it.
            if steps < 20:
                for server in (servers[steps], servers[-1 - steps]):
                    await as_role(changes[steps % 3], {"id": server, "other": other.id})
                await make_server(web.id, f"added-{steps:02}")
            # Every other time the next page is read before the change was worked off.
            if steps % 2 == 0:
                await drained(worker, rebuilder.beside)
            steps += 1
            assert steps < 100
        await drained(worker, rebuilder.beside)
    finally:
        stop.set()
        await searching

    assert problems == []
    assert steps > 12
    assert searches > steps
    [request] = await requests()
    assert (request.state, request.error) == ("done", None)
    assert (await search.index("servers"))["createdAt"] != old
    hits = (await reader.search("servers", "", limit=1000))["hits"]
    assert {hit["id"]: hit for hit in hits} == await _servers_index_from_postgresql(indexer_sessions)
