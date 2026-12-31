"""The outbox when Meilisearch, the vault door or one document fails: rows wait for their next try, what someone may no
longer find goes at once, and no text leaves unredacted."""

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from approvals_helpers import as_role
from auth_helpers import make_group, make_server
from executor_helpers import stored_secret
from indexer_helpers import drained, forget_outbox, found, make_linked_server, outbox, rows
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from vault_door_helpers import refusing_door

from app.indexer import documents
from app.indexer import outbox as outbox_module
from app.indexer.outbox import Outbox
from app.search.client import Meili, MeiliForbidden
from app.search.indexes import INDEXES, next_name
from app.search.keys import INDEXER, value
from app.vault.door import door, use_door

VALUE = b"Tr0ub4dor-and-3-horses"


@contextmanager
def door_down() -> Iterator[None]:
    before = door()
    use_door(refusing_door())
    try:
        yield
    finally:
        use_door(before)


class Between(httpx.AsyncBaseTransport):
    """Passes requests on to the real Meilisearch, save those `refusal` has an answer or an error for."""

    def __init__(self, refusal) -> None:
        self._refusal = refusal
        self._real = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return self._refusal(request) or await self._real.handle_async_request(request)

    async def aclose(self) -> None:
        await self._real.aclose()


@pytest.fixture
async def worker_behind(search, indexer_sessions):
    """Makes the outbox's worker with a Meilisearch that refuses what the given function says."""
    clients = []

    def make(refusal) -> Outbox:
        key = value(os.environ["TEST_MEILI_MASTER_KEY"], INDEXER)
        clients.append(Meili(os.environ["TEST_MEILI_URL"], key, transport=Between(refusal)))
        return Outbox(indexer_sessions, clients[-1])

    yield make
    for client in clients:
        await client.close()


def refuse_everything(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def writes(request: httpx.Request) -> list[dict]:
    """The documents a request writes."""
    return json.loads(request.content) if request.url.path.endswith("/documents") else []


async def make_due() -> None:
    """Lets the time to every next try pass."""
    await as_role("UPDATE search_outbox SET next_try_at = now()")


async def waiting() -> list[tuple[str, int, str | None]]:
    """The rows not done as (entity_id, attempts, last_error)."""
    return [(row.entity_id, row.attempts, row.last_error) for row in await rows() if row.done_at is None]


async def spoil(monkeypatch, meili_master, item: str) -> None:
    """Makes Meilisearch refuse the item's document. It checks _geo only where it may be filtered by."""
    settings = {"filterableAttributes": [*INDEXES["servers"].settings()["filterableAttributes"], "_geo"]}
    await meili_master.wait(await meili_master.set_settings("servers", settings))
    finished = documents.finished

    async def finished_badly(drafts):
        return [{**doc, "_geo": "bad"} if doc["id"] == item else doc for doc in await finished(drafts)]

    monkeypatch.setattr(documents, "finished", finished_badly)


async def test_while_meilisearch_is_down_rows_wait_and_then_go_through(worker, worker_behind):
    group = str((await make_group("Web")).id)

    assert await worker_behind(refuse_everything).drain() == 1

    assert await waiting() == [(group, 1, "unreachable")]
    assert await found("servers", "") == set()

    # Not before its next try.
    assert await worker.drain() == 0
    await make_due()
    assert await worker.drain() == 1
    assert await found("servers", "web") == {group}
    [row] = await rows()
    assert row.done_at is not None and row.last_error is None


async def test_the_next_try_doubles_from_2_seconds_to_5_minutes(worker_behind):
    await make_group("Web")
    worker = worker_behind(refuse_everything)

    for attempts, seconds in enumerate([2, 4, 8, 16, 32, 64, 128, 256, 300, 300], start=1):
        before = datetime.now(UTC)
        assert await worker.drain() == 1
        after = datetime.now(UTC)
        [row] = await rows()
        assert row.attempts == attempts
        assert before <= row.next_try_at - timedelta(seconds=seconds) <= after
        await make_due()


async def test_an_index_that_does_not_answer_does_not_hold_the_next(worker_behind):
    group = str((await make_group("Web")).id)
    secret = str(await stored_secret("backup-key", VALUE, env_var=None))
    worker = worker_behind(lambda request: httpx.Response(503) if "/indexes/servers/" in request.url.path else None)

    assert await worker.drain() == 2

    assert await waiting() == [(group, 1, "http_503")]
    assert await found("secrets", "backup") == {secret}


async def test_one_bad_document_does_not_hold_the_others(worker, meili_master, monkeypatch, caplog):
    group = await make_group("Web")
    gone = await make_server(group.id, "web-00")
    await drained(worker)
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})
    servers = [str((await make_server(group.id, f"web-0{n}")).id) for n in (1, 2, 3)]
    bad = servers[1]
    await spoil(monkeypatch, meili_master, bad)

    with caplog.at_level(logging.DEBUG, logger="app"):
        assert await worker.drain() == 4

    assert await found("servers", "") == {str(group.id), servers[0], servers[2]}
    assert await waiting() == [(bad, 1, "invalid_document_geo_field")]
    [record] = [r for r in caplog.records if r.name == "app.indexer"]
    assert record.getMessage() == f"Not indexed, will be tried again: server {bad}"
    assert "web-0" not in caplog.text


async def test_a_document_refused_with_its_request_is_tried_alone_too(worker_behind):
    """Meilisearch refuses some bodies before it makes a task of them, such as one too large."""
    group = await make_group("Web")
    good, bad = [str((await make_server(group.id, name)).id) for name in ("web-01", "web-02")]

    def too_large(request: httpx.Request) -> httpx.Response | None:
        if bad in [doc["id"] for doc in writes(request)]:
            return httpx.Response(413, json={"code": "payload_too_large"})

    assert await worker_behind(too_large).drain() == 3

    assert await found("servers", "") == {str(group.id), good}
    assert await waiting() == [(bad, 1, "payload_too_large")]


async def test_meilisearch_going_down_between_single_items_leaves_the_rest_waiting(worker_behind):
    """What went through before is done."""
    group = await make_group("Web")
    servers = [str((await make_server(group.id, name)).id) for name in ("web-01", "web-02")]

    def failing(request: httpx.Request) -> httpx.Response | None:
        sent = [doc["id"] for doc in writes(request)]
        if len(sent) > 1:
            return httpx.Response(413, json={"code": "payload_too_large"})
        if sent == servers[:1]:
            return httpx.Response(503)

    assert await worker_behind(failing).drain() == 3

    assert await found("servers", "") == {str(group.id)}
    assert await waiting() == [(server, 1, "http_503") for server in servers]


async def test_a_moved_server_that_fails_alone_is_hidden(worker, meili_master, monkeypatch):
    """Its old document would still name the old group's readers. A changed one keeps its old document."""
    group, other = await make_group("Web"), await make_group("Databases")
    moved, changed = [(await make_server(group.id, name)).id for name in ("gateway", "mailhost")]
    await drained(worker)
    await forget_outbox()
    await as_role("UPDATE servers SET server_group_id = :group WHERE id = :id", {"group": other.id, "id": moved})
    assert await worker.drain() == 1  # into the rows of the server and what follows it
    await spoil(monkeypatch, meili_master, str(moved))

    assert await worker.drain() == 1

    assert await found("servers", "gateway") == set()
    assert await found("servers", "mailhost") == {str(changed)}
    assert await waiting() == [(str(moved), 1, "invalid_document_geo_field")]

    await forget_outbox()
    await as_role("UPDATE servers SET role = 'cache' WHERE id = :id", {"id": changed})
    await spoil(monkeypatch, meili_master, str(changed))
    assert await worker.drain() == 1
    assert await found("servers", "mailhost") == {str(changed)}


async def test_while_the_door_is_down_no_text_is_written_and_deletions_go_through(worker, worker_behind):
    group = await make_group("Web")
    gone, changed = [(await make_server(group.id, name, role="proxy")).id for name in ("web-01", "web-02")]
    await drained(worker)
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone})
    await as_role("UPDATE servers SET role = 'database' WHERE id = :id", {"id": changed})
    secret = str(await stored_secret("backup-key", VALUE, env_var=None))
    written = []

    with door_down():
        # append() answers None: the request goes on.
        assert await worker_behind(lambda request: written.extend(writes(request))).drain() == 3

    assert written == []
    assert await found("servers", "") == {str(group.id), str(changed)}
    assert await found("servers", "proxy") == {str(changed)}
    assert await waiting() == [(str(changed), 1, "vault_unavailable"), (secret, 1, "vault_unavailable")]

    await make_due()
    await drained(worker)
    assert await found("servers", "database") == {str(changed)}
    assert await found("secrets", "backup") == {secret}
    assert await outbox() == []


async def test_a_server_moved_while_the_door_is_down_is_hidden_at_once_and_returns(worker, search, meili_master):
    server, entry, call = await make_linked_server()
    await drained(worker)
    beside = next_name("servers")
    await search.wait(await search.create_index(beside))
    await search.wait(await search.write(beside, [{"id": str(server)}]))
    other = await make_group("Databases")
    await forget_outbox()
    await as_role("UPDATE servers SET server_group_id = :group WHERE id = :id", {"group": other.id, "id": server})

    with door_down():
        assert await worker.drain(frozenset({"servers"})) == 1  # into the rows of the server and what follows it
        assert await worker.drain(frozenset({"servers"})) == 3

    assert str(server) not in await found("servers", "")
    assert await search.count(beside) == 0
    assert await found("approvals", "") == set()
    # The entry keeps its own group, so nobody loses it.
    assert await found("kb", "") == {str(entry)}
    assert sorted(await waiting()) == sorted((str(i), 1, "vault_unavailable") for i in (server, entry, call))

    await make_due()
    await drained(worker)
    for index, item in (("servers", server), ("approvals", call)):
        [back] = [hit for hit in (await meili_master.search(index, ""))["hits"] if hit["id"] == str(item)]
        assert back["group_ids"] == [str(other.id)]
    assert await outbox() == []


async def test_a_crash_before_marking_writes_the_same_document_again(worker, monkeypatch):
    group = str((await make_group("Web")).id)
    with monkeypatch.context() as patched:
        patched.setattr(
            outbox_module, "_DONE", text("UPDATE search_outbox SET task_uid = CAST(:task AS bigint) / 0"
                                         " WHERE id = ANY(:ids)"),
        )
        with pytest.raises(DBAPIError):
            await worker.drain()
    assert await found("servers", "") == {group}
    assert await waiting() == [(group, 0, None)]

    assert await worker.drain() == 1

    assert await found("servers", "") == {group}
    assert await outbox() == []


async def test_a_refused_key_is_raised_and_leaves_the_rows_as_they_were(search, indexer_sessions):
    group = str((await make_group("Web")).id)
    stranger = Meili(os.environ["TEST_MEILI_URL"], "not-a-key")
    try:
        with pytest.raises(MeiliForbidden):
            await Outbox(indexer_sessions, stranger).drain()
    finally:
        await stranger.close()

    [row] = await rows()
    assert (row.entity_id, row.attempts, row.last_error, row.done_at) == (group, 0, None, None)
    assert row.next_try_at == row.created_at
