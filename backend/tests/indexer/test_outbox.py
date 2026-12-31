"""The outbox worked off against a real Meilisearch: every change of an indexed item reaches its index, with the
documents that follow it, and a row is done only for what was written. Rows come from the triggers, never by hand."""

from collections.abc import Awaitable, Callable
from typing import NamedTuple
from uuid import UUID

import pytest
from agents_helpers import make_session
from approvals_helpers import as_role, make_approval, make_tool_call
from audit_helpers import put_event
from auth_helpers import make_group, make_server, make_user
from conftest import owner_session
from executor_helpers import stored_secret
from indexer_helpers import drained, forget_outbox, found, outbox
from kb_helpers import draft, person_author, save_as
from sqlalchemy import select

from app.indexer import documents
from app.indexer import outbox as outbox_module
from app.indexer.outbox import Outbox
from app.kb import service
from app.search.indexes import INDEXES, next_name
from app.search.models import SearchOutbox

VALUE = b"Tr0ub4dor-and-3-horses"


@pytest.fixture
def worker(search, indexer_sessions) -> Outbox:
    """The outbox as the indexer works it off: with its database role and its key."""
    return Outbox(indexer_sessions, search)


async def rows() -> list[SearchOutbox]:
    """Every row of the outbox, done or not, in the order they were added."""
    async with owner_session() as session:
        return list(await session.scalars(select(SearchOutbox).order_by(SearchOutbox.id)))


async def make_person() -> UUID:
    return (await make_user(email="ann@example.com", name="Winifred", enrolled=False, platform_role=None))[0].id


async def add_server() -> UUID:
    return (await make_server((await make_group("Web")).id, "web-01", role="proxy")).id


async def add_group() -> UUID:
    return (await make_group("Web", "Storefront")).id


async def add_entry() -> UUID:
    owner, _ = await make_user(enrolled=False)
    author = await person_author(owner)
    return (await save_as(author, service.create, None, "runbook", draft(title="Restarting nginx"))).entry.id


async def add_agent_session() -> UUID:
    return await make_session(await make_person(), None, title="Cleaning disks")


async def add_remote_session() -> UUID:
    return await as_role(
        "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account, reason)"
        " VALUES (gen_random_uuid(), :user, 'web-01', :group, 'ops', 'Inventory') RETURNING id",
        {"user": await make_person(), "group": (await make_group("Web")).id},
    )


async def add_proposal() -> UUID:
    call = await make_tool_call(await make_person())
    await make_approval(call, await add_server(), "uptime")
    return call


async def add_secret() -> UUID:
    return await stored_secret("backup-key", VALUE, env_var=None)


class Life(NamedTuple):
    """An item added, changed and deleted, with a word only the first and only the second document holds."""

    entity: str
    add: Callable[[], Awaitable[UUID]]
    before: str
    change: str
    after: str
    delete: str


LIVES = [
    Life(
        "server", add_server, "proxy", "UPDATE servers SET role = 'database' WHERE id = :id", "database",
        "DELETE FROM servers WHERE id = :id",
    ),
    Life(
        "server_group", add_group, "storefront",
        "UPDATE server_groups SET description = 'Warehouse' WHERE id = :id", "warehouse",
        "DELETE FROM server_groups WHERE id = :id",
    ),
    Life(
        "kb_entry", add_entry, "restarting", "UPDATE kb_entries SET title = 'Upgrading' WHERE id = :id", "upgrading",
        "DELETE FROM kb_entries WHERE id = :id",
    ),
    Life(
        "agent_session", add_agent_session, "cleaning",
        "UPDATE agent_sessions SET title = 'Rotating logs' WHERE id = :id", "rotating",
        "DELETE FROM agent_sessions WHERE id = :id",
    ),
    Life(
        "remote_session", add_remote_session, "inventory",
        "UPDATE remote_sessions SET reason = 'Maintenance' WHERE id = :id", "maintenance",
        "DELETE FROM remote_sessions WHERE id = :id",
    ),
    Life(
        "proposal", add_proposal, "waiting",
        "UPDATE approvals SET state = 'expired', decided_at = now() WHERE tool_call_id = :id", "expired",
        "DELETE FROM approvals WHERE tool_call_id = :id",
    ),
    Life(
        "secret", add_secret, "backup", "UPDATE secrets SET name = 'mirror-key' WHERE id = :id", "mirror",
        "DELETE FROM secrets WHERE id = :id",
    ),
    Life(
        "user", make_person, "winifred", "UPDATE users SET name = 'Bartholomew' WHERE id = :id", "bartholomew",
        "DELETE FROM users WHERE id = :id",
    ),
]


@pytest.mark.parametrize("life", LIVES, ids=lambda life: life.entity)
async def test_an_item_added_changed_and_deleted(worker, life):
    index = documents.INDEX_OF[life.entity]

    item = str(await life.add())
    await drained(worker)
    assert await found(index, life.before) == {item}

    await as_role(life.change, {"id": UUID(item)})
    await drained(worker)
    assert (await found(index, life.before), await found(index, life.after)) == (set(), {item})

    await as_role(life.delete, {"id": UUID(item)})
    await drained(worker)
    assert item not in await found(index, "")
    assert await outbox() == []


async def test_an_audit_event_is_found_by_its_number(worker):
    """An event is never changed or deleted: its page and its row in the outbox know it by number."""
    event = await put_event(reason="Quarterly inspection")

    await drained(worker)

    assert await found("audit", "quarterly") == {str(event.seq)}


def test_every_entity_has_a_life():
    assert {life.entity for life in LIVES} | {"audit_event"} == set(documents.INDEX_OF)


async def test_nothing_due_takes_no_row(worker):
    assert await worker.drain() == 0


async def test_a_row_whose_next_try_is_later_waits(worker):
    group = await make_group("Web")
    await as_role("UPDATE search_outbox SET next_try_at = now() + interval '1 minute'")

    assert await worker.drain() == 0

    assert await outbox() == [("server_group", str(group.id), False)]
    assert await found("servers", "") == set()


async def test_two_rows_of_one_item_write_it_once(worker, search):
    group = await make_group("Web")
    await as_role("UPDATE server_groups SET description = 'Storefront' WHERE id = :id", {"id": group.id})

    assert await worker.drain() == 2

    first, second = await rows()
    assert first.task_uid == second.task_uid
    assert (await search.wait(first.task_uid))["details"]["receivedDocuments"] == 1
    assert await found("servers", "storefront") == {str(group.id)}


async def test_rows_are_done_with_the_task_of_their_index(worker, search):
    await make_group("Web")
    await stored_secret("backup-key", VALUE, env_var=None)

    await worker.drain()

    done = await rows()
    assert [row.entity for row in done] == ["server_group", "secret"]
    assert all(row.done_at is not None and row.last_error is None for row in done)
    tasks = [await search.wait(row.task_uid) for row in done]
    assert [(task["indexUid"], task["type"]) for task in tasks] == [
        ("servers", "documentAdditionOrUpdate"), ("secrets", "documentAdditionOrUpdate"),
    ]


async def test_one_batch_writes_one_item_and_deletes_another_of_the_same_index(worker):
    group = await make_group("Web")
    gone = await make_server(group.id, "web-01")
    await drained(worker)
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})
    added = await make_server(group.id, "web-02")

    assert await worker.drain() == 2

    assert await found("servers", "") == {str(group.id), str(added.id)}
    assert await outbox() == []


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


async def test_a_renamed_server_brings_its_entries_and_proposals(worker):
    server, entry, call = await make_linked_server()
    await drained(worker)
    await as_role("UPDATE servers SET name = 'edge' WHERE id = :id", {"id": server})

    assert await worker.drain() == 1
    # Each once, though the proposal has two rows for the server.
    assert sorted(await outbox()) == sorted(
        [("server", str(server), False), ("kb_entry", str(entry), False), ("proposal", str(call), False)]
    )

    await drained(worker)
    assert await found("servers", "edge") == {str(server)}
    assert await found("kb", "edge") == {str(entry)}
    assert await outbox() == []


async def test_a_moved_server_hides_itself_and_its_proposals_first(worker, meili_master):
    """An entry keeps its own group, so nobody loses it with the server's move."""
    server, entry, call = await make_linked_server()
    await drained(worker)
    other = await make_group("Databases")
    await forget_outbox()
    await as_role("UPDATE servers SET server_group_id = :group WHERE id = :id", {"group": other.id, "id": server})

    assert await worker.drain() == 1
    assert sorted(await outbox()) == sorted(
        [("server", str(server), True), ("kb_entry", str(entry), False), ("proposal", str(call), True)]
    )

    await drained(worker)
    [moved] = (await meili_master.search("approvals", ""))["hits"]
    assert moved["group_ids"] == [str(other.id)]
    assert f"group_admin:{other.id}" in moved["readers"]


async def test_a_renamed_group_brings_its_servers(worker):
    group, other = await make_group("Web"), await make_group("Databases")
    servers = {str((await make_server(group.id, name)).id) for name in ("web-01", "web-02")}
    await make_server(other.id, "db-01")
    await drained(worker)
    await as_role("UPDATE server_groups SET name = 'Storefront' WHERE id = :id", {"id": group.id})

    await drained(worker)

    assert await found("servers", "storefront") == servers | {str(group.id)}


async def test_a_new_approval_brings_its_session(worker):
    """A session is found by the servers its commands were proposed for."""
    server, person = await add_server(), await make_person()
    session = await make_session(person, None)
    call = await make_tool_call(person, session_id=session)
    await drained(worker)
    assert await found("sessions", "gateway") == set()

    await make_approval(call, server, "uptime", server_name="gateway")
    await drained(worker)

    assert await found("sessions", "gateway") == {str(session)}
    assert await found("approvals", "gateway") == {str(call)}


async def test_more_rows_than_a_batch_are_all_done(worker, monkeypatch):
    monkeypatch.setattr(outbox_module, "BATCH", 3)
    group = await make_group("Web")
    servers = {str((await make_server(group.id, f"web-0{n}")).id) for n in range(6)}

    assert [await worker.drain() for _ in range(4)] == [3, 3, 1, 0]

    assert await found("servers", "") == servers | {str(group.id)}
    assert await outbox() == []


async def test_a_change_made_while_a_batch_runs_keeps_its_own_row(worker, monkeypatch):
    server = await add_server()
    await drained(worker)
    await as_role("UPDATE servers SET role = 'cache' WHERE id = :id", {"id": server})
    finished = documents.finished

    async def finished_late(drafts):
        """The person's next change comes after the document was built and before it is written."""
        await as_role("UPDATE servers SET role = 'database' WHERE id = :id", {"id": server})
        return await finished(drafts)

    with monkeypatch.context() as patched:
        patched.setattr(documents, "finished", finished_late)
        assert await worker.drain() == 1

    assert await found("servers", "cache") == {str(server)}
    assert await outbox() == [("server", str(server), False)]

    await drained(worker)
    assert await found("servers", "database") == {str(server)}


async def test_with_a_next_index_beside_both_get_the_change(worker, search, meili_master):
    beside = next_name("servers")
    await search.wait(await search.create_index(beside))
    await search.wait(await search.set_settings(beside, INDEXES["servers"].settings()))
    group = await make_group("Web")
    server = await make_server(group.id, "web-01")
    await stored_secret("backup-key", VALUE, env_var=None)

    async def held() -> list[set[str]]:
        return [{hit["id"] for hit in (await meili_master.search(name, ""))["hits"]} for name in ("servers", beside)]

    await drained(worker, frozenset({"servers"}))
    assert await held() == [{str(group.id), str(server.id)}] * 2

    await as_role("DELETE FROM servers WHERE id = :id", {"id": server.id})
    await drained(worker, frozenset({"servers"}))
    assert await held() == [{str(group.id)}] * 2
    # A write to an index that is not being built would create it, without settings.
    assert await meili_master.index(next_name("secrets")) is None
