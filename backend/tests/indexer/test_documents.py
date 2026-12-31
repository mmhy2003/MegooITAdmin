"""The documents the indexer builds: what each type holds and who may find it, that no text leaves unredacted, and the
pages and counts a rebuild uses. Everything is read as the indexer's role, so a missing grant fails here."""

import json
import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from agents_helpers import ASK, add_row, make_session
from approvals_helpers import approve, as_role, decide, end_tool_call, make_approval, make_tool_call
from audit_helpers import put_event
from auth_helpers import add_grant, make_group, make_server, make_user
from conftest import owner_session
from executor_helpers import stored_secret
from kb_helpers import draft, make_summary, person_author, save_as
from sqlalchemy import select
from vault_door_helpers import INDEXER_TOKEN, caller_door, refusing_door, vault_app
from vault_helpers import make_secret

from app.agents.models import ToolCall
from app.approvals.models import Approval
from app.approvals.views import proposal_state
from app.audit import Actor, Person, Target, changes
from app.core.db_roles import API_ROLE
from app.executor.files import canonical
from app.indexer import documents
from app.indexer.documents import Draft
from app.kb import service
from app.kb.schemas import MAX_BODY
from app.vault.crypto import VaultError
from app.vault.door import use_door

NOW = datetime(2026, 12, 31, 9, 30, tzinfo=UTC)
WHEN = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)
VALUE = "Tr0ub4dor-and-3-horses"
TOKEN = "ghp_" + "a1B2" * 9


@pytest.fixture
async def read(clean_search, vault_door, executor_sessions, indexer_sessions):
    """Reads as the indexer does: its own role, and its own token at the vault door."""
    use_door(caller_door(vault_app(executor_sessions), INDEXER_TOKEN))  # vault_door puts the settings' door back
    async with indexer_sessions() as db:
        yield db


@pytest.fixture
def as_backend(read, executor_sessions):
    """For the time of the block the vault door is asked as the backend, which writes the entries: the indexer may not
    ask for one group's redaction."""

    @contextmanager
    def asked():
        app = vault_app(executor_sessions)
        use_door(caller_door(app))
        try:
            yield
        finally:
            use_door(caller_door(app, INDEXER_TOKEN))

    return asked


async def dated(table: str, column: str, item_id: UUID) -> None:
    await as_role(f"UPDATE {table} SET {column} = :at WHERE id = :id", {"at": WHEN, "id": item_id})


async def document(db, entity: str, item_id: UUID) -> dict:
    drafts = await documents.build(db, entity, [str(item_id)], NOW)
    assert list(drafts) == [str(item_id)]
    [found] = await documents.finished(list(drafts.values()))
    return found


def made(**over) -> Draft:
    values = {"id": "7", "type": "server", "readers": ["platform"], "updated_at": WHEN, "texts": {"title": "web-01"}}
    return Draft(**(values | over))


async def test_a_server(read):
    group = await make_group("Web")
    server = await make_server(group.id, "web-01", address="10.1.2.3", role="proxy", tags=("nginx", "blue"))
    await dated("servers", "updated_at", server.id)

    assert await document(read, "server", server.id) == {
        "id": str(server.id),
        "type": "server",
        "title": "web-01",
        "address": "10.1.2.3",
        "os": "linux",
        "role": "proxy",
        "group": "Web",
        "tags": ["blue", "nginx"],
        "readers": ["platform", f"group:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_server_without_a_role_or_tags(read):
    group = await make_group("Web")
    server = await make_server(group.id, "win-01", os="windows")

    found = await document(read, "server", server.id)

    assert (found["os"], found["role"], found["tags"]) == ("windows", "", [])


async def test_each_server_keeps_its_own_tags_and_group(read):
    web, databases = await make_group("Web"), await make_group("Databases")
    one = await make_server(web.id, "web-01", tags=("nginx",))
    two = await make_server(databases.id, "db-01", tags=("postgres",))

    drafts = await documents.build(read, "server", [str(one.id), str(two.id)], NOW)

    assert {i: (d.texts["tags"], d.texts["group"], d.group_ids) for i, d in drafts.items()} == {
        str(one.id): (["nginx"], "Web", [str(web.id)]),
        str(two.id): (["postgres"], "Databases", [str(databases.id)]),
    }


async def test_a_server_group(read):
    group = await make_group("Web", "Front ends")
    await dated("server_groups", "created_at", group.id)

    assert await document(read, "server_group", group.id) == {
        "id": str(group.id),
        "type": "server_group",
        "title": "Web",
        "description": "Front ends",
        "readers": ["platform", f"group:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_group_without_a_description(read):
    group = await make_group("Web")

    assert (await document(read, "server_group", group.id))["description"] == ""


async def test_a_person_with_group_roles(read):
    """Each role once, however many groups it is held in."""
    user, _ = await make_user(email="ann@example.com", name="Ann", enrolled=False, platform_role=None)
    for name, role in (("Web", "operator"), ("Databases", "admin"), ("Mail", "operator")):
        await add_grant(user.id, (await make_group(name)).id, role)
    await dated("users", "created_at", user.id)

    assert await document(read, "user", user.id) == {
        "id": str(user.id),
        "type": "user",
        "title": "Ann",
        "email": "ann@example.com",
        "role": ["admin", "operator"],
        "disabled": False,
        "readers": ["owner"],
        "group_ids": [],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_disabled_auditor_and_a_person_without_a_role(read):
    auditor, _ = await make_user(email="eve@example.com", enrolled=False, platform_role="auditor", disabled=True)
    nobody, _ = await make_user(email="bob@example.com", enrolled=False, platform_role=None)

    first, second = await document(read, "user", auditor.id), await document(read, "user", nobody.id)

    assert (first["role"], first["disabled"]) == (["auditor"], True)
    assert (second["role"], second["disabled"]) == ([], False)


async def test_a_group_secret(read):
    group = await make_group("Web")
    secret = await stored_secret("db-password", VALUE.encode(), group_id=group.id, env_var="DB_PASSWORD")
    await as_role("UPDATE secrets SET description = 'The main database' WHERE id = :id", {"id": secret})
    await dated("secrets", "updated_at", secret)

    assert await document(read, "secret", secret) == {
        "id": str(secret),
        "type": "secret",
        "title": "db-password",
        "description": "The main database",
        "env_var": "DB_PASSWORD",
        "kind": "password",
        "readers": ["owner", f"secret_manager:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_platform_secret_is_only_the_owners(read):
    secret = await stored_secret("root-token", VALUE.encode(), env_var=None)

    found = await document(read, "secret", secret)

    assert (found["readers"], found["group_ids"]) == (["owner"], [])
    assert (found["description"], found["env_var"], found["kind"]) == ("", "", "password")


async def test_a_group_entry(read, as_backend):
    group = await make_group("Web")
    two, one = await make_server(group.id, "web-02"), await make_server(group.id, "web-01")
    owner, _ = await make_user(enrolled=False)
    written = draft(tags=["nginx", "ports"], server_ids=[two.id, one.id])
    with as_backend():
        entry = (await save_as(await person_author(owner), service.create, group.id, "resolution", written)).entry
    await dated("kb_entries", "updated_at", entry.id)

    assert await document(read, "kb_entry", entry.id) == {
        "id": str(entry.id),
        "type": "kb_entry",
        "title": "Nginx will not start",
        "body": "Port 80 was taken.",
        "kind": "resolution",
        "tags": ["nginx", "ports"],
        "servers": ["web-01", "web-02"],
        "readers": ["platform", f"group:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_platform_entry_is_everyones(read, as_backend):
    owner, _ = await make_user(enrolled=False)
    with as_backend():
        entry = (await save_as(await person_author(owner), service.create, None, "runbook", draft())).entry

    found = await document(read, "kb_entry", entry.id)

    assert (found["readers"], found["group_ids"], found["servers"]) == (["everyone"], [], [])


async def test_a_summary_is_its_persons_and_has_no_groups(read, as_backend):
    """The groups its session touched stay out: the Knowledge page's group filter does not return summaries."""
    person, _ = await make_user(email="ann@example.com", enrolled=False, platform_role=None)
    group = await make_group("Web")
    with as_backend():
        entry = await make_summary(person, [group.id], "What Ann asked")

    found = await document(read, "kb_entry", entry.id)

    assert (found["title"], found["kind"]) == ("What Ann asked", "interaction_summary")
    assert (found["readers"], found["group_ids"]) == (["platform", f"user:{person.id}"], [])


async def test_a_summary_whose_person_is_gone_is_not_everyones(read, as_backend):
    person, _ = await make_user(email="ann@example.com", enrolled=False, platform_role=None)
    with as_backend():
        entry = await make_summary(person)
    await as_role("UPDATE kb_entries SET reader_user_id = NULL WHERE id = :id", {"id": entry.id})

    assert (await document(read, "kb_entry", entry.id))["readers"] == ["platform"]


async def test_an_entry_holds_its_current_versions_body(read, as_backend):
    owner, _ = await make_user(enrolled=False)
    author = await person_author(owner)
    with as_backend():
        entry = (await save_as(author, service.create, None, "runbook", draft())).entry
        await save_as(author, service.change, entry.id, draft(title="Port 80", body="Stop Apache first."), 1)

    found = await document(read, "kb_entry", entry.id)

    assert (found["title"], found["body"]) == ("Port 80", "Stop Apache first.")


async def test_an_entrys_servers_have_their_names_of_now(read, as_backend):
    group = await make_group("Web")
    server = await make_server(group.id, "web-01")
    owner, _ = await make_user(enrolled=False)
    with as_backend():
        entry = (
            await save_as(
                await person_author(owner), service.create, group.id, "runbook", draft(server_ids=[server.id])
            )
        ).entry
    await as_role("UPDATE servers SET name = 'edge-01' WHERE id = :id", {"id": server.id})

    assert (await document(read, "kb_entry", entry.id))["servers"] == ["edge-01"]


async def test_an_agent_session(read):
    """The first message is the person's first, not an earlier note or a later message; each server is there once."""
    person, _ = await make_user(email="ann@example.com", name="Ann", enrolled=False, platform_role=None)
    session = await make_session(
        person.id, None, ("system", {"text": "A note"}), ("user", {"text": "Is the disk full?"}),
        ("assistant", {"text": "No."}), ("user", {"text": "And the memory?"}), title="Disk check",
    )
    for name in ("web-02", "web-01", "web-02"):
        await make_approval(await make_tool_call(person.id, session_id=session), None, "df -h", server_name=name)
    await dated("agent_sessions", "started_at", session)

    assert await document(read, "agent_session", session) == {
        "id": str(session),
        "type": "agent_session",
        "title": "Disk check",
        "first_message": "Is the disk full?",
        "servers": ["web-01", "web-02"],
        "person": "Ann",
        "readers": ["platform", f"user:{person.id}"],
        "group_ids": [],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_an_ended_agent_session_is_dated_by_its_end(read):
    person, _ = await make_user(enrolled=False)
    session = await make_session(person.id, None, ASK)
    await dated("agent_sessions", "ended_at", session)

    assert (await document(read, "agent_session", session))["updated_at"] == int(WHEN.timestamp())


async def test_a_session_without_a_title_takes_its_first_message(read):
    person, _ = await make_user(enrolled=False)
    session = await make_session(person.id, None, ("user", {"text": "Is the\ndisk full?"}), title=None)

    found = await document(read, "agent_session", session)

    assert (found["title"], found["first_message"]) == ("Is the disk full?", "Is the\ndisk full?")


@pytest.mark.parametrize("content", [None, {"text": 7}, "plain", {}])
async def test_a_session_without_a_first_message(read, content):
    """No message at all, or one that holds no text."""
    person, _ = await make_user(enrolled=False)
    session = await make_session(person.id, None, title=None)
    if content is not None:
        await add_row(session, "user", content, user_id=person.id)

    found = await document(read, "agent_session", session)

    assert (found["title"], found["first_message"], found["servers"]) == ("", "", [])


async def test_each_session_keeps_its_own_message_servers_and_person(read):
    sessions = {}
    for name in ("Ann", "Bob"):
        person, _ = await make_user(email=f"{name.lower()}@example.com", name=name, enrolled=False, platform_role=None)
        session = await make_session(person.id, None, ("user", {"text": f"{name} asks"}))
        call = await make_tool_call(person.id, session_id=session)
        await make_approval(call, None, "uptime", server_name=f"{name}-server")
        sessions[str(session)] = (f"{name} asks", [f"{name}-server"], name)

    drafts = await documents.build(read, "agent_session", list(sessions), NOW)

    assert {
        i: (d.texts["first_message"], d.texts["servers"], d.texts["person"]) for i, d in drafts.items()
    } == sessions


async def test_a_remote_session_before_and_after_it_ends(read):
    person, _ = await make_user(email="ann@example.com", name="Ann", enrolled=False, platform_role=None)
    group = await make_group("Web")
    session = await as_role(
        "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account, reason, started_at)"
        " VALUES (gen_random_uuid(), :user, 'web-01', :group, 'ops', 'Disk alert', :at) RETURNING id",
        {"user": person.id, "group": group.id, "at": WHEN},
    )
    shown = {
        "id": str(session),
        "type": "remote_session",
        "title": "ops on web-01",
        "servers": ["web-01"],
        "account": "ops",
        "reason": "Disk alert",
        "person": "Ann",
        "readers": ["platform"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }

    assert await document(read, "remote_session", session) == shown

    ended = WHEN + timedelta(minutes=5)
    await as_role(
        "UPDATE remote_sessions SET ended_at = :at, end_reason = 'closed', reason = NULL WHERE id = :id",
        {"at": ended, "id": session},
    )

    assert await document(read, "remote_session", session) == shown | {
        "reason": "", "updated_at": int(ended.timestamp()),
    }


async def proposed(user_id: UUID, arguments: object = None) -> UUID:
    """A tool call that gives the agent's arguments, and no approval yet."""
    call = await make_tool_call(user_id)
    await as_role(
        "UPDATE tool_calls SET arguments = CAST(:arguments AS jsonb) WHERE id = :id",
        {"id": call, "arguments": json.dumps({} if arguments is None else arguments)},
    )
    return call


async def test_a_proposal_of_two_servers_and_two_steps(read):
    """One document, with each command, server and secret name once, in the order they run."""
    person, _ = await make_user(email="ann@example.com", enrolled=False, platform_role=None)
    group = await make_group("Web")
    servers = [await make_server(group.id, name) for name in ("web-02", "Web-01")]
    call = await proposed(person.id, {"reason": "Disk is full", "undo": "Nothing to undo"})
    for step, command, names in ((2, "systemctl restart nginx", ["TOKEN", "DB_KEY"]), (1, "df -h", ["DB_KEY"])):
        for server in servers:
            await make_approval(call, server.id, command, names, step=step, server_name=server.name)
    newest = await as_role("SELECT max(created_at) FROM approvals WHERE tool_call_id = :id", {"id": call})

    assert await document(read, "proposal", call) == {
        "id": str(call),
        "type": "proposal",
        "title": "df -h",
        "commands": ["df -h", "systemctl restart nginx"],
        "servers": ["Web-01", "web-02"],
        "secret_names": ["DB_KEY", "TOKEN"],
        "reason": ["Disk is full"],
        "state": "waiting",
        "readers": ["platform", f"user:{person.id}", f"group_admin:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(newest.timestamp()),
    }


async def test_each_proposal_keeps_its_own_rows(read):
    group = await make_group("Web")
    server = await make_server(group.id, "web-01")
    expected = {}
    for name in ("ann", "bob"):
        person, _ = await make_user(email=f"{name}@example.com", enrolled=False, platform_role=None)
        call = await proposed(person.id, {"reason": f"{name} asks"})
        await make_approval(call, server.id, f"echo {name}", server_name=f"{name}-server")
        expected[str(call)] = ([f"echo {name}"], [f"{name}-server"], [f"{name} asks"], f"user:{person.id}")

    drafts = await documents.build(read, "proposal", list(expected), NOW)

    assert {
        i: (d.texts["commands"], d.texts["servers"], d.texts["reason"], d.readers[1]) for i, d in drafts.items()
    } == expected


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        (canonical("/etc/motd", False, content="Welcome\nto \"web\""), '/etc/motd\nWelcome\nto "web"'),
        (canonical("/etc/empty", False, content=""), "/etc/empty"),
        (
            canonical("/etc/hosts", True, edits=[("old one", "new one"), ("old two", "")]),
            "/etc/hosts\nnew one\nold one\nold two",
        ),
    ],
)
async def test_a_file_write_shows_its_path_and_text(read, written, shown):
    person, _ = await make_user(enrolled=False)
    server = await make_server((await make_group("Web")).id, "web-01")
    call = await proposed(person.id)
    await make_approval(call, server.id, written, kind="file_write", server_name="web-01")

    found = await document(read, "proposal", call)

    assert (found["commands"], found["title"]) == ([shown], " ".join(shown.split()))


async def test_an_edited_command_shows_only_the_new_one(read):
    """The replaced row is history, yet its server's group still counts for who may read, as on the page."""
    person, _ = await make_user(enrolled=False)
    before, after = await make_group("Before"), await make_group("After")
    call = await proposed(person.id)
    old = await make_approval(
        call, (await make_server(before.id, "old-01")).id, "rm -rf /tmp/a", ["OLD_KEY"], server_name="old-01"
    )
    await decide(old, "replaced", person.id)
    await make_approval(
        call, (await make_server(after.id, "new-01")).id, "rm /tmp/a", ["NEW_KEY"], server_name="new-01",
        replaces_id=old, edited_by_id=person.id, role=API_ROLE,
    )

    found = await document(read, "proposal", call)

    assert (found["title"], found["commands"]) == ("rm /tmp/a", ["rm /tmp/a"])
    assert (found["servers"], found["secret_names"]) == (["new-01"], ["NEW_KEY"])
    assert set(found["readers"]) == {
        "platform", f"user:{person.id}", f"group_admin:{before.id}", f"group_admin:{after.id}",
    }
    assert found["group_ids"] == sorted([str(before.id), str(after.id)])


async def test_a_proposal_whose_server_is_gone_keeps_its_name(read):
    person, _ = await make_user(enrolled=False)
    server = await make_server((await make_group("Web")).id, "web-01")
    call = await proposed(person.id)
    await make_approval(call, server.id, "df -h", server_name="web-01")
    await as_role("DELETE FROM servers WHERE id = :id", {"id": server.id})

    found = await document(read, "proposal", call)

    assert (found["servers"], found["group_ids"]) == (["web-01"], [])
    assert found["readers"] == ["platform", f"user:{person.id}"]


@pytest.mark.parametrize(
    ("decided", "ended", "state"),
    [
        (None, None, "waiting"),
        ("approved", None, "approved"),
        ("approved", ("run", "completed"), "run"),
        ("rejected", ("rejected", "rejected"), "rejected"),
        ("expired", None, "expired"),
        (None, ("rejected", "expired"), "expired"),
        (None, ("failed", "caller_gone"), "withdrawn"),
    ],
)
async def test_a_proposals_state_is_the_pages(read, decided, ended, state):
    person, _ = await make_user(enrolled=False)
    server = await make_server((await make_group("Web")).id, "web-01")
    call = await proposed(person.id)
    # A replaced row must not count: with it no proposal would be approved.
    old = await make_approval(call, server.id, "df", server_name="web-01")
    await decide(old, "replaced", person.id)
    row = await make_approval(
        call, server.id, "df -h", server_name="web-01", replaces_id=old, edited_by_id=person.id, role=API_ROLE
    )
    if decided == "approved":
        await approve(row, person.id)
    elif decided is not None:
        await decide(row, decided, person.id)
    if ended is not None:
        await end_tool_call(call, *ended)

    found = await document(read, "proposal", call)

    async with owner_session() as session:
        live = select(Approval).where(Approval.tool_call_id == call, Approval.state != "replaced")
        on_page = proposal_state(await session.get(ToolCall, call), (await session.scalars(live)).all())
    assert found["state"] == on_page == state


async def test_a_rejected_proposals_reason_and_time(read):
    """Beside the agent's own reason, once however many servers it was asked for, and dated by the decision."""
    person, _ = await make_user(enrolled=False)
    group = await make_group("Web")
    call = await proposed(person.id, {"reason": "Disk is full"})
    later = datetime.now(UTC) + timedelta(hours=1)
    for name in ("web-01", "web-02"):
        row = await make_approval(call, (await make_server(group.id, name)).id, "df -h", server_name=name)
        await as_role(
            "UPDATE approvals SET state = 'rejected', rejected_by_id = :by, reason = 'Not now', decided_at = :at"
            " WHERE id = :id",
            {"id": row, "by": person.id, "at": later},
        )

    found = await document(read, "proposal", call)

    assert (found["reason"], found["updated_at"]) == (["Disk is full", "Not now"], int(later.timestamp()))


@pytest.mark.parametrize("arguments", [{}, {"reason": 7}, ["reason"], "reason"])
async def test_a_proposal_without_a_reason(read, arguments):
    person, _ = await make_user(enrolled=False)
    call = await proposed(person.id, arguments)
    await make_approval(call, None, "df -h")

    assert (await document(read, "proposal", call))["reason"] == []


async def test_a_tool_call_without_an_approval_has_no_document(read):
    person, _ = await make_user(enrolled=False)
    bare, asked = await make_tool_call(person.id), await make_tool_call(person.id)
    await make_approval(asked, None, "df -h", step=1)
    await make_approval(asked, None, "uptime", step=2)

    assert list(await documents.build(read, "proposal", [str(bare), str(asked)], NOW)) == [str(asked)]
    assert await documents.page(read, "proposal", None, 5, NOW) == [str(asked)]
    assert await documents.count(read, "approvals", NOW) == 1


async def test_an_audit_event(read):
    person, group = str(uuid4()), str(uuid4())
    event = await put_event(
        time=WHEN,
        action="execution.started",
        actor=Actor.system("executor"),
        on_behalf_of=Person(id=person, name="Ann"),
        target=Target(type="server", id=str(uuid4()), name="web-01"),
        context={"server_group_id": group},
        reason="Disk alert",
        result_detail={"command": "df -h"},
    )

    assert await document(read, "audit_event", event.seq) == {
        "id": str(event.seq),
        "type": "audit_event",
        "title": "execution.started web-01",
        "actor": "executor",
        "on_behalf_of": "Ann",
        "target": "web-01",
        "reason": "Disk alert",
        "command": "df -h",
        "action": "execution.started",
        "result": "success",
        "readers": ["platform", f"user:{person}", f"group_admin:{group}"],
        "group_ids": [group],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_bare_audit_event(read):
    event = await put_event(time=WHEN, action="auth.signed_in", actor=Actor.human("a-person", "Ann"))

    found = await document(read, "audit_event", event.seq)

    assert (found["title"], found["actor"], found["readers"]) == (
        "auth.signed_in", "Ann", ["platform", "user:a-person"],
    )
    assert [found[name] for name in ("on_behalf_of", "target", "reason", "command")] == [""] * 4
    assert found["group_ids"] == []


async def test_an_event_about_a_group_is_of_that_group(read):
    group = str(uuid4())
    event = await put_event(time=WHEN, target=Target(type="server_group", id=group, name="Web"))

    found = await document(read, "audit_event", event.seq)

    assert (found["group_ids"], found["readers"][-1]) == ([group], f"group_admin:{group}")


@pytest.mark.parametrize(
    ("detail", "change", "command"),
    [
        ({"command": "df -h"}, None, "df -h"),
        ({"step": 1}, changes({"command": "rm -rf /tmp/a"}, {"command": "rm /tmp/a"}), "rm /tmp/a"),
        (None, changes({"command": "uptime"}, {}), ""),
        ({"command": ["df"]}, {"command": "df"}, ""),
        ({"step": 1}, {"name": {"before": "a", "after": "b"}}, ""),
    ],
)
async def test_an_audit_events_command(read, detail, change, command):
    """What ran, or what an edit changed the command to."""
    event = await put_event(time=WHEN, result_detail=detail, change=change)

    assert (await document(read, "audit_event", event.seq))["command"] == command


async def test_an_old_audit_event_has_no_document_and_is_not_counted(read):
    since = documents.audit_since(NOW)
    old = await put_event(time=since - timedelta(milliseconds=1))
    first = await put_event(time=since)

    drafts = await documents.build(read, "audit_event", [str(old.seq), str(first.seq)], NOW)

    assert list(drafts) == [str(first.seq)]
    assert await documents.page(read, "audit_event", None, 5, NOW) == [str(first.seq)]
    assert await documents.count(read, "audit", NOW) == 1


async def test_pages_of_audit_events_follow_numbers_not_text(read):
    seqs = [str((await put_event(time=WHEN)).seq) for _ in range(11)]
    assert seqs == [str(n) for n in range(1, 12)]

    assert await documents.page(read, "audit_event", "8", 2, NOW) == ["9", "10"]
    assert await documents.page(read, "audit_event", "10", 2, NOW) == ["11"]


async def test_a_deleted_item_has_no_document(read):
    group = await make_group("Web")
    kept, gone = await make_server(group.id, "web-01"), await make_server(group.id, "web-02")
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})

    assert list(await documents.build(read, "server", [str(gone.id), str(kept.id)], NOW)) == [str(kept.id)]


@pytest.mark.parametrize(
    "entity", ["server", "server_group", "kb_entry", "agent_session", "remote_session", "proposal", "secret", "user"]
)
async def test_an_id_nothing_has_gives_no_document(read, entity):
    assert await documents.build(read, entity, [str(uuid4())], NOW) == {}


async def test_an_audit_number_nothing_has_gives_no_document(read):
    assert await documents.build(read, "audit_event", ["1"], NOW) == {}


async def test_pages_return_every_id_once(read):
    group = await make_group("Web")
    ids = {str((await make_server(group.id, f"web-{n}")).id) for n in range(5)}
    pages, after = [], None

    while page := await documents.page(read, "server", after, 2, NOW):
        pages.append(page)
        after = page[-1]

    assert [len(page) for page in pages] == [2, 2, 1]
    returned = [item for page in pages for item in page]
    assert len(returned) == 5 and set(returned) == ids


async def test_the_count_of_servers_adds_the_groups(read):
    web = await make_group("Web")
    await make_group("Empty")
    for name in ("web-01", "web-02", "web-03"):
        await make_server(web.id, name)
    await make_secret("db-password", web.id)
    await make_user(enrolled=False)

    counts = {index: await documents.count(read, index, NOW) for index in ("servers", "secrets", "users")}

    assert counts == {"servers": 5, "secrets": 1, "users": 1}


async def test_the_count_of_sessions_adds_both_kinds(read, as_backend):
    """An agent session each for the summary and the bare one, and a remote session."""
    person, _ = await make_user(enrolled=False)
    with as_backend():
        entry = await make_summary(person)
    await make_session(person.id, None)
    await as_role(
        "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account)"
        " VALUES (gen_random_uuid(), :user, 'web-01', gen_random_uuid(), 'ops')",
        {"user": person.id},
    )

    assert {index: await documents.count(read, index, NOW) for index in ("kb", "sessions")} == {
        "kb": 1, "sessions": 3,
    }
    assert await documents.page(read, "kb_entry", None, 2, NOW) == [str(entry.id)]


async def test_a_stored_secrets_value_is_redacted(read):
    """The secret is of a group the server is not in: every secret of the vault counts."""
    await stored_secret("DB_KEY", VALUE.encode(), group_id=(await make_group("Databases")).id)
    server = await make_server((await make_group("Web")).id, "web-01", role=f"proxy {VALUE}")

    assert (await document(read, "server", server.id))["role"] == "proxy [REDACTED:DB_KEY]"


async def test_secret_like_text_is_masked(read):
    group = await make_group("Web", f"Deploys with {TOKEN}")

    assert (await document(read, "server_group", group.id))["description"] == "Deploys with [SECRET-LIKE]"


async def test_redaction_leaves_ids_readers_and_fixed_words(read):
    """A secret whose value is an ID or a fixed word must not break who finds the document."""
    await stored_secret("ODD", b"3f0c2f8e-odd")
    draft = made(
        id="3f0c2f8e-odd", readers=["user:3f0c2f8e-odd"], group_ids=["3f0c2f8e-odd"],
        fixed={"state": "3f0c2f8e-odd"}, texts={"title": "3f0c2f8e-odd"},
    )

    assert await documents.finished([draft]) == [
        {
            "id": "3f0c2f8e-odd",
            "type": "server",
            "readers": ["user:3f0c2f8e-odd"],
            "group_ids": ["3f0c2f8e-odd"],
            "state": "3f0c2f8e-odd",
            "title": "[REDACTED:ODD]",
            "updated_at": int(WHEN.timestamp()),
        }
    ]


async def test_each_text_returns_to_its_own_field_and_document(read):
    drafts = [
        made(id="1", texts={"title": "one", "tags": ["a", "b"], "role": ""}),
        made(id="2", texts={"title": "two", "tags": [], "role": "proxy"}),
    ]

    assert [(d["title"], d["tags"], d["role"]) for d in await documents.finished(drafts)] == [
        ("one", ["a", "b"], ""),
        ("two", [], "proxy"),
    ]


async def test_a_title_is_one_line_of_at_most_200_characters(read):
    [found] = await documents.finished([made(texts={"title": "  df\n\t-h " + "x" * 300})])

    assert found["title"] == "df -h " + "x" * 194


async def test_a_value_across_the_titles_cut_leaves_no_part_of_itself(read):
    await stored_secret("DB_KEY", VALUE.encode())
    before = "x" * 190 + " "

    [found] = await documents.finished([made(texts={"title": before + VALUE})])

    assert found["title"] == before + "[REDACTED"
    assert VALUE[:4] not in found["title"]


async def test_a_text_too_long_to_redact_is_left_out(read, caplog):
    fits, too_long = "y" * MAX_BODY, "z" * (MAX_BODY + 1)

    with caplog.at_level(logging.WARNING, logger="app.indexer"):
        [found] = await documents.finished([made(texts={"title": "web-01", "role": too_long, "description": fits})])

    assert (found["title"], found["role"], found["description"]) == ("web-01", "", fits)
    [record] = [r for r in caplog.records if r.name == "app.indexer"]
    assert record.getMessage() == "Left out a text too long to redact: server 7, role"


async def test_nothing_is_finished_while_the_vault_door_is_down(read):
    use_door(refusing_door())

    with pytest.raises(VaultError):
        await documents.finished([made()])


async def test_no_drafts_ask_the_vault_door_nothing(read):
    use_door(refusing_door())

    assert await documents.finished([]) == []


@pytest.mark.parametrize(
    "now",
    [NOW, datetime(2026, 12, 31, tzinfo=UTC), datetime(2027, 1, 1, 1, 30, tzinfo=timezone(timedelta(hours=2)))],
)
def test_audit_events_count_from_midnight_utc_90_days_back(now):
    assert documents.audit_since(now) == datetime(2026, 10, 2, tzinfo=UTC)
