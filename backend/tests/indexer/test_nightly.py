"""The nightly check, against a real Meilisearch: when it is due, what it removes, and which indexes it has rebuilt."""

from datetime import UTC, datetime, timedelta

import pytest
from approvals_helpers import as_role
from auth_helpers import make_group, make_server, make_user
from executor_helpers import stored_secret
from indexer_helpers import asked, drained, ended, found

from app.indexer import nightly as nightly_module
from app.indexer.documents import audit_since
from app.indexer.nightly import Nightly, last_due
from app.search.indexes import INDEXES

VALUE = "Tr0ub4dor-and-3-horses"
# The first check that is due after the indexes were built, which is now.
NIGHT = last_due(datetime.now(UTC)) + timedelta(days=1)


@pytest.fixture(autouse=True)
def again_at_once(monkeypatch):
    monkeypatch.setattr(nightly_module, "AGAIN_AFTER", 0)


@pytest.fixture
def nightly(built, search, indexer_sessions, rebuilder):
    """The nightly check as the indexer runs it, with its database role and its key, after all indexes were built."""
    return Nightly(indexer_sessions, search, rebuilder)


async def checked() -> set[datetime]:
    """The different times at which the indexes were last checked."""
    return set(await as_role("SELECT array_agg(checked_at) FROM search_indexes"))


async def add_row(entity_id: str, entity: str = "server", done_at: datetime | None = None) -> None:
    """A row that is done, or one that failed and is tried again later."""
    await as_role(
        "INSERT INTO search_outbox (entity, entity_id, done_at, next_try_at)"
        " VALUES (:entity, :id, :done, now() + interval '5 minutes')",
        {"entity": entity, "id": entity_id, "done": done_at},
    )


async def old_rows() -> list[str]:
    """The IDs of the rows that add_row added with a name that begins with "old"."""
    return await as_role("SELECT array_agg(entity_id ORDER BY id) FROM search_outbox WHERE entity_id LIKE 'old%'") or []


async def lose(search, index: str, item) -> None:
    """Deletes a document without the indexer knowing."""
    await search.wait(await search.delete(index, [str(item)]))


@pytest.mark.parametrize(
    ("now", "due"),
    [
        ("2026-03-10T02:59:59.999999+00:00", "2026-03-09T03:00:00+00:00"),
        ("2026-03-10T03:00:00+00:00", "2026-03-10T03:00:00+00:00"),
        ("2026-03-10T03:00:00.000001+00:00", "2026-03-10T03:00:00+00:00"),
        ("2026-03-10T23:59:00+00:00", "2026-03-10T03:00:00+00:00"),
        ("2026-03-10T04:30:00+02:00", "2026-03-09T03:00:00+00:00"),
    ],
)
def test_the_check_is_due_at_three_utc(now, due):
    assert last_due(datetime.fromisoformat(now)) == datetime.fromisoformat(due)


async def test_nothing_runs_before_it_is_due(nightly):
    before = await checked()
    await add_row("old", done_at=NIGHT - timedelta(days=30))

    await nightly.step(NIGHT - timedelta(seconds=1))
    assert (await old_rows(), await checked()) == (["old"], before)

    await nightly.step(NIGHT)
    assert (await old_rows(), await checked()) == ([], {NIGHT})


async def test_nothing_runs_while_an_index_was_never_built(nightly):
    await as_role("DELETE FROM search_indexes WHERE name = 'kb'")
    before = await checked()
    await add_row("old", done_at=NIGHT - timedelta(days=30))

    await nightly.step(NIGHT)

    assert (await old_rows(), await checked()) == (["old"], before)


async def test_a_missed_night_runs_at_once(nightly):
    now = NIGHT + timedelta(hours=9)
    await as_role("UPDATE search_indexes SET checked_at = :at WHERE name = 'kb'", {"at": NIGHT - timedelta(days=3)})
    await as_role("UPDATE search_indexes SET checked_at = :at WHERE name <> 'kb'", {"at": NIGHT})

    await nightly.step(now)

    assert await checked() == {now}


async def test_a_finished_run_does_not_run_again_before_the_next_night(nightly):
    await nightly.step(NIGHT)
    await add_row("old", done_at=NIGHT - timedelta(days=30))

    await nightly.step(NIGHT + timedelta(days=1, seconds=-1))
    assert (await old_rows(), await checked()) == (["old"], {NIGHT})

    await nightly.step(NIGHT + timedelta(days=1))
    assert (await old_rows(), await checked()) == ([], {NIGHT + timedelta(days=1)})


async def test_old_audit_documents_and_finished_rows_go_and_newer_ones_stay(nightly, search):
    since = int(audit_since(NIGHT).timestamp())
    before = await found("audit", "")
    await search.wait(
        await search.write("audit", [{"id": "old", "updated_at": since - 1}, {"id": "kept", "updated_at": since}])
    )
    await add_row("old-8-days", done_at=NIGHT - timedelta(days=8))
    await add_row("old-6-days", done_at=NIGHT - timedelta(days=6))
    await add_row("old-not-done")

    await nightly.step(NIGHT)

    assert await found("audit", "") == before | {"kept"}
    assert await old_rows() == ["old-6-days", "old-not-done"]


async def test_indexes_that_match_postgresql_are_left_alone(nightly, worker):
    await make_server((await make_group("Web")).id, "web-01")
    await drained(worker)

    await nightly.step(NIGHT)

    assert await asked() == []
    assert await checked() == {NIGHT}


async def test_a_lost_document_has_its_index_rebuilt_after_the_second_comparison(nightly, worker, rebuilder, search):
    server = await make_server((await make_group("Web")).id, "web-01")
    await make_user(enrolled=False)
    await drained(worker)
    await lose(search, "servers", server.id)

    await nightly.step(NIGHT)
    assert await asked() == []
    assert await checked() != {NIGHT}

    await nightly.step(NIGHT)
    assert await asked() == [("drift", ["servers"], "waiting")]
    assert await checked() == {NIGHT}

    await ended(rebuilder)
    assert str(server.id) in await found("servers", "")


async def test_the_second_comparison_waits_a_minute(nightly, worker, search, monkeypatch):
    monkeypatch.undo()
    group = await make_group("Web")
    await drained(worker)
    await lose(search, "servers", group.id)

    await nightly.step(NIGHT)
    await nightly.step(NIGHT + timedelta(seconds=59))
    assert await asked() == []

    await nightly.step(NIGHT + timedelta(seconds=60))
    assert await asked() == [("drift", ["servers"], "waiting")]


async def test_a_difference_that_is_gone_the_second_time_is_no_drift(nightly, worker, search):
    group = await make_group("Web")
    await drained(worker)
    await lose(search, "servers", group.id)
    await nightly.step(NIGHT)

    await search.wait(await search.write("servers", [{"id": str(group.id)}]))
    await nightly.step(NIGHT)

    assert await asked() == []
    assert await checked() == {NIGHT}


@pytest.mark.parametrize(
    ("waiting", "drifted"),
    [("server", ["users"]), ("server_group", ["users"]), ("server_and_linked", None)],
)
@pytest.mark.parametrize("from_the_start", [True, False])
async def test_an_index_with_a_waiting_row_is_not_compared(
    nightly, worker, search, waiting, drifted, from_the_start
):
    """A row that stands for several documents may concern any index."""
    group = await make_group("Web")
    user, _ = await make_user(enrolled=False)
    await drained(worker)
    await lose(search, "servers", group.id)
    await lose(search, "users", user.id)

    if from_the_start:
        await add_row(str(group.id), waiting)
        await nightly.step(NIGHT)
    else:
        await nightly.step(NIGHT)
        await add_row(str(group.id), waiting)
    await nightly.step(NIGHT)

    assert await asked() == ([("drift", drifted, "waiting")] if drifted else [])
    assert await checked() == {NIGHT}


async def test_a_value_set_after_the_last_build_has_all_indexes_rebuilt_without_it(nightly, worker, rebuilder):
    server = await make_server((await make_group("Web")).id, "web-01", role=VALUE)
    await drained(worker)
    assert await found("servers", VALUE) == {str(server.id)}
    await stored_secret("backup-key", VALUE.encode(), env_var=None)
    await drained(worker)

    await nightly.step(NIGHT)
    assert await asked() == [("secret_changed", list(INDEXES), "waiting")]
    assert await checked() == {NIGHT}

    await ended(rebuilder)
    assert await found("servers", VALUE) == set()
    assert await found("servers", "web-01") == {str(server.id)}

    # The indexes were built after the value was set: the next night has nothing to ask.
    await drained(worker)
    await nightly.step(NIGHT + timedelta(days=1))
    assert await asked() == [("secret_changed", list(INDEXES), "done")]


async def test_a_run_that_failed_begins_again(nightly, worker, search, monkeypatch):
    group = await make_group("Web")
    await drained(worker)
    await lose(search, "servers", group.id)
    before = await checked()

    async def lost(name):
        raise OSError

    with monkeypatch.context() as patched:
        patched.setattr(search, "count", lost)
        with pytest.raises(OSError):
            await nightly.step(NIGHT)
    assert await checked() == before

    await nightly.step(NIGHT)
    assert await asked() == []
    await nightly.step(NIGHT)
    assert await asked() == [("drift", ["servers"], "waiting")]
