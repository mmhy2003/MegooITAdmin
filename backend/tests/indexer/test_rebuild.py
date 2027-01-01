"""An index rebuilt beside the live one, against a real Meilisearch: filled from PostgreSQL a page at a time, swapped in
and checked, and what happens when the swap, the vault door, Meilisearch or one document fails."""

import logging
from datetime import UTC, datetime

import httpx
import pytest
from approvals_helpers import as_role
from audit_helpers import put_event
from auth_helpers import events, make_group, make_server
from conftest import owner_session
from executor_helpers import stored_secret
from indexer_helpers import (
    door_down,
    ended,
    forget_outbox,
    found,
    give_bad_geo,
    make_linked_server,
    outbox,
    requests,
)
from sqlalchemy import select, text

from app.audit import ActorType, AuditChainBusy, Result
from app.indexer import rebuild
from app.search.actions import SEARCH_REINDEXED
from app.search.client import MeiliMissing, MeiliUnavailable
from app.search.indexes import INDEXES, Index, next_name
from app.search.models import SearchIndex

# Every item that has a document, by index.
IDS = {
    "servers": "SELECT id::text FROM servers UNION SELECT id::text FROM server_groups",
    "kb": "SELECT id::text FROM kb_entries",
    "sessions": "SELECT id::text FROM agent_sessions UNION SELECT id::text FROM remote_sessions",
    "approvals": "SELECT DISTINCT tool_call_id::text FROM approvals",
    "secrets": "SELECT id::text FROM secrets",
    "users": "SELECT id::text FROM users",
    "audit": "SELECT seq::text FROM audit_log",
}


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    monkeypatch.setattr(rebuild, "PAGE", 2)


@pytest.fixture
def swaps(monkeypatch, search):
    """Lets a test replace the swap by a function that is given the pairs and the real swap, and lists the calls."""
    calls, real = [], search.swap

    def replace(stand_in):
        async def swap(pairs):
            calls.append(pairs)
            return await stand_in(pairs, real)

        monkeypatch.setattr(search, "swap", swap)
        monkeypatch.setattr(rebuild, "SWAP_WITHIN", 0.2)
        return calls

    return replace


async def nothing(pairs, real) -> int:
    """Answers like a swap that Meilisearch took, and swaps nothing."""
    return 0


async def kept() -> dict[str, SearchIndex]:
    """What search_indexes holds, by index."""
    async with owner_session() as session:
        return {row.name: row for row in await session.scalars(select(SearchIndex))}


async def created_at(search) -> dict[str, str]:
    return {name: (await search.index(name))["createdAt"] for name in INDEXES}


async def leftovers(search) -> list[str]:
    return [name for name in INDEXES if await search.index(next_name(name)) is not None]


async def add_stray(search, name: str) -> None:
    """Writes a document that PostgreSQL knows nothing of."""
    await search.wait(await search.write(name, [{"id": "stray", "title": "stray"}]))


async def test_all_seven_are_filled_from_postgresql_and_what_is_gone_is_removed(rebuilder, search, meili_master):
    await make_linked_server()
    await stored_secret("backup-key", b"Tr0ub4dor-and-3-horses", env_var=None)
    await as_role(
        "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account, reason)"
        " SELECT gen_random_uuid(), u.id, 'web-01', g.id, 'ops', 'Inventory' FROM users u, server_groups g"
    )
    await put_event(reason="Quarterly inspection")
    for name in INDEXES:
        await add_stray(search, name)
    expected = {}
    async with owner_session() as session:
        for name, query in IDS.items():
            expected[name] = set(await session.scalars(text(query)))
    assert all(expected.values())

    await rebuilder.ask("first_start", INDEXES)
    await ended(rebuilder)

    assert {name: await found(name, "") for name in INDEXES} == expected
    # With the settings from code: without them this filter is refused.
    for name in INDEXES:
        assert (await meili_master.search(name, "", filter='readers = "nobody"'))["hits"] == []
    [request] = await requests()
    assert (request.state, request.error) == ("done", None)
    assert request.started_at <= request.finished_at


async def test_a_rebuild_of_one_index_leaves_the_others_as_they_were(rebuilder, search):
    before = await created_at(search)
    await add_stray(search, "users")

    await rebuilder.ask("drift", ["servers"])
    await ended(rebuilder)

    after = await created_at(search)
    assert {name for name in INDEXES if after[name] != before[name]} == {"servers"}
    assert await found("users", "") == {"stray"}
    assert set(await kept()) == {"servers"}


async def test_the_next_indexes_are_gone_afterwards(rebuilder, search):
    await rebuilder.ask("drift", ["servers", "kb"])
    assert await rebuilder.step()
    assert await leftovers(search) == ["servers", "kb"]

    await ended(rebuilder)

    assert await leftovers(search) == []


async def test_a_leftover_next_index_is_removed_first(rebuilder, search):
    group = str((await make_group("Web")).id)
    await add_stray(search, next_name("servers"))

    await rebuilder.ask("drift", ["servers"])
    await ended(rebuilder)

    assert await found("servers", "") == {group}


async def test_the_indexes_being_built_are_named_while_they_are(rebuilder):
    assert rebuilder.beside == frozenset()
    await rebuilder.ask("drift", ["servers", "kb"])
    await rebuilder.step()
    assert rebuilder.beside == {"servers", "kb"}

    await ended(rebuilder)

    assert rebuilder.beside == frozenset()


async def test_the_state_of_a_rebuilt_index_is_kept(rebuilder, search):
    await make_server((await make_group("Web")).id, "web-01")
    before = datetime.now(UTC)
    await rebuilder.ask("first_start", ["servers"])
    await ended(rebuilder)

    row = (await kept())["servers"]
    [request] = await requests()
    assert row.settings_version == INDEXES["servers"].version
    assert before <= row.built_at == request.started_at
    assert row.documents == 2
    assert row.index_created_at == (await search.index("servers"))["createdAt"]

    await as_role("DELETE FROM servers")
    await as_role("UPDATE search_indexes SET settings_version = 0, checked_at = '2026-01-01T03:00Z'")
    await rebuilder.ask("settings_changed", ["servers"])
    await ended(rebuilder)

    again = (await kept())["servers"]
    assert (again.settings_version, again.documents) == (INDEXES["servers"].version, 1)
    assert again.built_at > row.built_at
    assert again.index_created_at == (await search.index("servers"))["createdAt"] != row.index_created_at
    # A rebuild is not the nightly check.
    assert again.checked_at == datetime(2026, 1, 1, 3, tzinfo=UTC)


async def test_a_rebuild_is_audited_with_its_cause_counts_and_result(rebuilder, swaps):
    await make_server((await make_group("Web")).id, "web-01")
    await rebuilder.ask("drift", ["servers", "kb"])
    await ended(rebuilder)
    await as_role(
        "INSERT INTO search_rebuilds (asked_by, reason, indexes) VALUES ('cli', 'command', ARRAY['servers'])"
    )
    swaps(nothing)
    await ended(rebuilder)

    done, failed = await events(SEARCH_REINDEXED)
    for event in (done, failed):
        assert (event.actor_type, event.actor_name) == (ActorType.SYSTEM, "indexer")
    assert done.result == Result.SUCCESS
    assert done.result_detail == {"cause": "drift", "asked_by": "indexer", "documents": {"servers": 2, "kb": 0}}
    assert failed.result == Result.FAILURE
    assert failed.result_detail == {
        "cause": "command", "asked_by": "cli", "documents": {"servers": 2}, "error": "swap_not_applied",
    }


async def test_progress_grows_page_by_page(rebuilder):
    group = await make_group("Web")
    for number in range(3):
        await make_server(group.id, f"web-0{number}")
    await rebuilder.ask("drift", ["servers"])

    seen = []
    while await rebuilder.step():
        [request] = await requests()
        seen.append((request.state, request.progress["servers"]))

    assert seen == [
        ("running", [0, 4]),
        ("running", [2, 4]),
        ("running", [3, 4]),  # the third server ends the servers
        ("running", [4, 4]),
        ("done", [4, 4]),
    ]


async def test_a_bad_document_is_skipped_and_waits_in_the_outbox(rebuilder, monkeypatch, caplog):
    group = await make_group("Web")
    servers = sorted([str((await make_server(group.id, f"web-0{n}")).id) for n in (1, 2, 3)])
    bad = servers[1]
    settings = Index.settings

    def with_geo(index: Index) -> dict:
        plain = settings(index)
        return {**plain, "filterableAttributes": [*plain["filterableAttributes"], "_geo"]}

    monkeypatch.setattr(Index, "settings", with_geo)
    give_bad_geo(monkeypatch, bad)
    await forget_outbox()

    await rebuilder.ask("drift", ["servers"])
    with caplog.at_level(logging.DEBUG, logger="app"):
        await ended(rebuilder)

    assert await found("servers", "") == {str(group.id), servers[0], servers[2]}
    assert (await outbox())[0] == ("server", bad, False)
    [request] = await requests()
    assert (request.state, request.progress) == ("done", {"servers": [3, 4]})
    [record] = [r for r in caplog.records if r.name == "app.indexer"]
    assert record.getMessage() == f"Left out of the rebuild, will be tried again: server {bad}"
    assert "web-0" not in caplog.text


async def test_a_swap_that_did_nothing_fails_and_leaves_the_live_index(rebuilder, search, swaps):
    await add_stray(search, "servers")
    before = await created_at(search)
    calls = swaps(nothing)

    await rebuilder.ask("drift", ["servers", "kb"])
    await ended(rebuilder)

    [request] = await requests()
    assert (request.state, request.error) == ("failed", "swap_not_applied")
    assert request.finished_at is not None
    assert calls == [[("servers", "servers_next"), ("kb", "kb_next")]]
    assert await created_at(search) == before
    assert await found("servers", "") == {"stray"}
    assert await kept() == {}
    assert await leftovers(search) == []
    assert rebuilder.beside == frozenset()


@pytest.mark.parametrize("applied", [True, False])
async def test_a_swap_whose_answer_is_lost_is_never_sent_again(rebuilder, swaps, applied):
    """A second swap would put the old index back. The creation times tell whether the first one came through."""
    group = str((await make_group("Web")).id)

    async def lost(pairs, real):
        if applied:
            await real(pairs)
        raise MeiliUnavailable("unreachable")

    calls = swaps(lost)
    await rebuilder.ask("drift", ["servers"])
    await ended(rebuilder)

    assert len(calls) == 1
    [request] = await requests()
    assert (request.state, request.error) == (("done", None) if applied else ("failed", "swap_not_applied"))
    assert await found("servers", "") == ({group} if applied else set())


async def test_a_busy_audit_chain_after_the_swap_leaves_the_build_to_the_next_step(
    rebuilder, search, swaps, monkeypatch
):
    """The swap is live by then, but its transaction is undone: the same build ends later, without a second swap."""
    group = str((await make_group("Web")).id)
    real_record, tries = rebuild.record, []

    async def busy_once(db, event):
        tries.append(event.action)
        if len(tries) == 1:
            raise AuditChainBusy("the audit chain stayed locked for 5s")
        return await real_record(db, event)

    async def applied(pairs, real) -> int:
        return await real(pairs)

    calls = swaps(applied)
    monkeypatch.setattr(rebuild, "SWAP_WITHIN", 60.0)  # this swap is a real one
    monkeypatch.setattr(rebuild, "record", busy_once)
    await rebuilder.ask("drift", ["servers", "kb"])
    with pytest.raises(AuditChainBusy):
        await ended(rebuilder)

    [request] = await requests()
    assert (request.state, request.finished_at) == ("running", None)
    assert await kept() == {}
    assert await events(SEARCH_REINDEXED) == []
    assert await found("servers", "") == {group}
    assert rebuilder.beside == {"servers", "kb"}  # the old indexes still get the changes

    assert await rebuilder.step()

    [again] = await requests()
    assert (again.id, again.state, again.error) == (request.id, "done", None)
    assert again.started_at == request.started_at
    assert calls == [[("servers", "servers_next"), ("kb", "kb_next")]]
    [event] = await events(SEARCH_REINDEXED)
    assert event.result == Result.SUCCESS
    live = await created_at(search)
    assert {name: row.index_created_at for name, row in (await kept()).items()} == {
        name: live[name] for name in ("servers", "kb")
    }
    assert await found("servers", "") == {group}
    assert await leftovers(search) == []
    assert rebuilder.beside == frozenset()
    assert not await rebuilder.step()


async def test_old_indexes_that_cannot_be_deleted_do_not_fail_a_rebuild_that_is_live(rebuilder, search, monkeypatch):
    group = str((await make_group("Web")).id)

    async def lost(name):
        raise MeiliMissing("task_not_found")

    monkeypatch.setattr(search, "delete_index", lost)
    await rebuilder.ask("drift", ["servers"])
    await ended(rebuilder)

    [request] = await requests()
    assert (request.state, request.error) == ("done", None)
    assert len(await events(SEARCH_REINDEXED)) == 1
    assert await found("servers", "") == {group}


async def test_a_door_that_is_down_pauses_the_build_which_goes_on_later(rebuilder):
    group = str((await make_group("Web")).id)
    await rebuilder.ask("drift", ["servers"])
    with door_down():
        assert await rebuilder.step()  # prepares the index
        assert await rebuilder.step()  # there is no server
        assert not await rebuilder.step()
        assert not await rebuilder.step()

    [request] = await requests()
    assert (request.state, request.progress) == ("running", {"servers": [0, 1]})
    assert rebuilder.beside == {"servers"}

    await ended(rebuilder)

    [request] = await requests()
    assert request.state == "done"
    assert await found("servers", "") == {group}


async def test_after_600_seconds_without_getting_through_the_build_fails(rebuilder, search, monkeypatch):
    """Counted from the last step that got through."""
    now = 1000.0
    monkeypatch.setattr(rebuild, "monotonic", lambda: now)
    await add_stray(search, "servers")
    group = await make_group("Web")
    for number in range(4):
        await make_server(group.id, f"web-0{number}")
    await rebuilder.ask("drift", ["servers"])
    await rebuilder.step()
    now += 599
    with door_down():
        assert not await rebuilder.step()
    assert await rebuilder.step()
    now += 599
    with door_down():
        assert not await rebuilder.step()
        now += 1
        await ended(rebuilder)

    [request] = await requests()
    assert (request.state, request.error, request.progress) == ("failed", "vault_unavailable", {"servers": [2, 5]})
    [event] = await events(SEARCH_REINDEXED)
    assert event.result_detail["error"] == "vault_unavailable"
    assert await found("servers", "") == {"stray"}
    assert await leftovers(search) == []


async def test_while_meilisearch_is_down_the_build_pauses_and_can_still_fail(rebuilder, search, monkeypatch):
    group = str((await make_group("Web")).id)
    await rebuilder.ask("drift", ["servers"])

    async def refuse(method, path, **_):
        raise httpx.ConnectError("connection refused")

    with monkeypatch.context() as patched:
        patched.setattr(search._http, "request", refuse)
        assert not await rebuilder.step()
        [request] = await requests()
        assert (request.state, request.error) == ("running", None)

    assert await rebuilder.step()  # prepares the index

    with monkeypatch.context() as patched:
        patched.setattr(search._http, "request", refuse)
        patched.setattr(rebuild, "GIVE_UP", 0)
        await ended(rebuilder)
    [request] = await requests()
    assert (request.state, request.error) == ("failed", "unreachable")
    # Nothing could be deleted: the next build does.
    assert await leftovers(search) == ["servers"]

    await rebuilder.ask("drift", ["servers"])
    await ended(rebuilder)
    assert await found("servers", "") == {group}
    assert await leftovers(search) == []


async def test_a_request_leaves_out_what_another_covers(rebuilder):
    await rebuilder.ask("first_start", ["kb", "servers"])
    await rebuilder.ask("drift", ["users", "kb"])
    await rebuilder.ask("drift", ["servers", "users"])
    assert [(r.asked_by, r.reason, r.indexes) for r in await requests()] == [
        ("indexer", "first_start", ["servers", "kb"]), ("indexer", "drift", ["users"]),
    ]

    await rebuilder.step()  # the oldest first
    await rebuilder.ask("drift", ["servers"])
    assert [r.state for r in await requests()] == ["running", "waiting"]

    await ended(rebuilder)
    await rebuilder.ask("drift", ["servers"])
    assert [r.state for r in await requests()] == ["done", "done", "waiting"]


async def test_nothing_asked_is_nothing_to_do(rebuilder):
    assert not await rebuilder.step()
