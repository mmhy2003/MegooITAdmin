"""The triggers that note each change of an indexed table in the outbox, in the change's own transaction: which rows a
statement adds, which changes add none, and that no service needs a right on the outbox."""

from typing import NamedTuple
from uuid import UUID, uuid4

import pytest
from approvals_helpers import as_role, make_approval, make_tool_call
from audit_helpers import put_event
from auth_helpers import add_grant, make_group, make_server, make_user
from conftest import owner_session
from indexer_helpers import forget_outbox, outbox
from sqlalchemy import text
from vault_helpers import make_secret

from app.core.db_roles import AGENT_ROLE, API_ROLE, GATEWAY_ROLE, INDEXER_ROLE

FUNCTIONS = ("search_outbox_add", "search_outbox_add_call")
# Tables the indexer reads that need no trigger, and why.
UNTRIGGERED = {
    "agent_messages": "a session's first message is written with the session",
    "kb_versions": "a new version changes its entry",
}


async def make_entry(group_id: UUID | None, title: str, *server_ids: UUID) -> UUID:
    """Inserts a runbook that links the servers, as the owner, without a version."""
    entry_id = await as_role(
        "INSERT INTO kb_entries (id, server_group_id, type, title, current_version, state)"
        " VALUES (gen_random_uuid(), :group, 'runbook', :title, 1, 'verified') RETURNING id",
        {"group": group_id, "title": title},
    )
    for server_id in server_ids:
        await as_role(
            "INSERT INTO kb_entry_servers (entry_id, server_id) VALUES (:entry, :server)",
            {"entry": entry_id, "server": server_id},
        )
    return entry_id


@pytest.fixture
async def items(clean_search) -> dict[str, UUID]:
    """One item of each kind by name, with an empty outbox, and `new`: an ID nothing has yet. A `bare_…` item holds
    nothing that would go with it when a case deletes it."""
    group = (await make_group("Web", "Front ends")).id
    person = (await make_user(email="ann@example.com", name="Ann", enrolled=False, platform_role=None))[0].id
    server = (await make_server(group, "web-01", role="proxy", tags=("nginx",))).id
    call = await make_tool_call(person)
    made = {
        "new": uuid4(),
        "group": group,
        "other_group": (await make_group("Databases")).id,
        "bare_group": (await make_group("Empty")).id,
        "server": server,
        "bare_server": (await make_server(group, "web-02")).id,
        "entry": await make_entry(group, "Nginx will not start", server),
        "bare_entry": await make_entry(None, "House rules"),
        "session": await as_role("SELECT session_id FROM tool_calls WHERE id = :id", {"id": call}),
        "bare_session": await as_role(
            "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model)"
            " VALUES (gen_random_uuid(), :user, 'probe', 'litellm', 'probe-model') RETURNING id",
            {"user": person},
        ),
        "remote": await as_role(
            "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account)"
            " VALUES (gen_random_uuid(), :user, 'web-01', :group, 'ops') RETURNING id",
            {"user": person, "group": group},
        ),
        "call": call,
        "approval": await make_approval(call, server, "uptime"),
        "secret": await make_secret("db-password", group),
        "person": person,
        "bare_person": (await make_user(email="bob@example.com", enrolled=False, platform_role=None))[0].id,
        "grant": (await add_grant(person, group)).id,
    }
    await forget_outbox()
    return made


class Case(NamedTuple):
    """A statement on the items, the trigger that notes it, and the rows it adds: (entity, the item's name, hide)."""

    trigger: str
    what: str
    sql: str
    rows: list[tuple[str, str, bool]]


CASES = [
    Case(
        "servers_search_added", "insert",
        "INSERT INTO servers (id, server_group_id, name, address, port, os)"
        " VALUES (:new, :group, 'web-03', '10.0.0.3', 22, 'linux')",
        [("server", "new", False)],
    ),
    Case(
        "servers_search_added", "delete", "DELETE FROM servers WHERE id = :bare_server",
        [("server", "bare_server", False)],
    ),
    Case(
        "servers_search_changed", "address", "UPDATE servers SET address = '10.9.9.9' WHERE id = :server",
        [("server", "server", False)],
    ),
    Case(
        "servers_search_changed", "os", "UPDATE servers SET os = 'windows' WHERE id = :server",
        [("server", "server", False)],
    ),
    Case(
        "servers_search_changed", "role-cleared", "UPDATE servers SET role = NULL WHERE id = :server",
        [("server", "server", False)],
    ),
    Case(
        "servers_search_renamed", "name", "UPDATE servers SET name = 'edge-01' WHERE id = :server",
        [("server_and_linked", "server", False)],
    ),
    Case(
        "servers_search_renamed", "name-and-address",
        "UPDATE servers SET name = 'edge-01', address = '10.9.9.9' WHERE id = :server",
        [("server_and_linked", "server", False)],
    ),
    Case(
        "servers_search_moved", "group", "UPDATE servers SET server_group_id = :other_group WHERE id = :server",
        [("server_and_linked", "server", True)],
    ),
    Case(
        "servers_search_moved", "group-name-and-role",
        "UPDATE servers SET server_group_id = :other_group, name = 'edge-01', role = 'edge' WHERE id = :server",
        [("server_and_linked", "server", True)],
    ),
    Case(
        "server_tags_search_any", "insert", "INSERT INTO server_tags (server_id, tag) VALUES (:server, 'blue')",
        [("server", "server", False)],
    ),
    Case(
        "server_tags_search_any", "update", "UPDATE server_tags SET tag = 'blue' WHERE server_id = :server",
        [("server", "server", False)],
    ),
    Case(
        "server_tags_search_any", "delete", "DELETE FROM server_tags WHERE server_id = :server",
        [("server", "server", False)],
    ),
    Case(
        "server_groups_search_added", "insert", "INSERT INTO server_groups (id, name) VALUES (:new, 'Mail')",
        [("server_group", "new", False)],
    ),
    Case(
        "server_groups_search_added", "delete", "DELETE FROM server_groups WHERE id = :bare_group",
        [("server_group", "bare_group", False)],
    ),
    Case(
        "server_groups_search_renamed", "name", "UPDATE server_groups SET name = 'Edge' WHERE id = :group",
        [("group_and_servers", "group", False)],
    ),
    Case(
        "server_groups_search_renamed", "name-and-description",
        "UPDATE server_groups SET name = 'Edge', description = 'Proxies' WHERE id = :group",
        [("group_and_servers", "group", False)],
    ),
    Case(
        "server_groups_search_described", "description-cleared",
        "UPDATE server_groups SET description = NULL WHERE id = :group",
        [("server_group", "group", False)],
    ),
    Case(
        "kb_entries_search_added", "insert",
        "INSERT INTO kb_entries (id, type, title, current_version, state)"
        " VALUES (:new, 'runbook', 'Restart nginx', 1, 'verified')",
        [("kb_entry", "new", False)],
    ),
    Case(
        "kb_entries_search_added", "delete", "DELETE FROM kb_entries WHERE id = :bare_entry",
        [("kb_entry", "bare_entry", False)],
    ),
    Case(
        "kb_entries_search_changed", "type", "UPDATE kb_entries SET type = 'resolution' WHERE id = :entry",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "kb_entries_search_changed", "title", "UPDATE kb_entries SET title = 'Port 80 is taken' WHERE id = :entry",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "kb_entries_search_changed", "tags", "UPDATE kb_entries SET tags = '{nginx}' WHERE id = :entry",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "kb_entries_search_changed", "version", "UPDATE kb_entries SET current_version = 2 WHERE id = :entry",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "kb_entries_search_changed", "updated-at",
        "UPDATE kb_entries SET updated_at = updated_at + interval '1 minute' WHERE id = :entry",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "kb_entries_search_moved", "group", "UPDATE kb_entries SET server_group_id = :other_group WHERE id = :entry",
        [("kb_entry", "entry", True)],
    ),
    Case(
        "kb_entries_search_moved", "platform-entry-to-a-group-and-title",
        "UPDATE kb_entries SET server_group_id = :group, title = 'Rules' WHERE id = :bare_entry",
        [("kb_entry", "bare_entry", True)],
    ),
    Case(
        "kb_entries_search_moved", "reader", "UPDATE kb_entries SET reader_user_id = :person WHERE id = :bare_entry",
        [("kb_entry", "bare_entry", True)],
    ),
    Case(
        "kb_entry_servers_search_any", "insert",
        "INSERT INTO kb_entry_servers (entry_id, server_id) VALUES (:entry, :bare_server)",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "kb_entry_servers_search_any", "delete", "DELETE FROM kb_entry_servers WHERE entry_id = :entry",
        [("kb_entry", "entry", False)],
    ),
    Case(
        "agent_sessions_search_added", "insert",
        "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model)"
        " VALUES (:new, :person, 'probe', 'litellm', 'probe-model')",
        [("agent_session", "new", False)],
    ),
    Case(
        "agent_sessions_search_added", "delete", "DELETE FROM agent_sessions WHERE id = :bare_session",
        [("agent_session", "bare_session", False)],
    ),
    Case(
        "agent_sessions_search_changed", "title", "UPDATE agent_sessions SET title = 'Disk full' WHERE id = :session",
        [("agent_session", "session", False)],
    ),
    Case(
        "agent_sessions_search_changed", "person",
        "UPDATE agent_sessions SET user_id = :bare_person WHERE id = :session",
        [("agent_session", "session", False)],
    ),
    Case(
        "agent_sessions_search_changed", "ended", "UPDATE agent_sessions SET ended_at = now() WHERE id = :session",
        [("agent_session", "session", False)],
    ),
    Case(
        "remote_sessions_search_added", "insert",
        "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account)"
        " VALUES (:new, :person, 'web-01', :group, 'ops')",
        [("remote_session", "new", False)],
    ),
    Case(
        "remote_sessions_search_added", "delete", "DELETE FROM remote_sessions WHERE id = :remote",
        [("remote_session", "remote", False)],
    ),
    Case(
        "remote_sessions_search_changed", "person",
        "UPDATE remote_sessions SET user_id = :bare_person WHERE id = :remote",
        [("remote_session", "remote", False)],
    ),
    Case(
        "remote_sessions_search_changed", "server-name",
        "UPDATE remote_sessions SET server_name = 'edge-01' WHERE id = :remote",
        [("remote_session", "remote", False)],
    ),
    Case(
        "remote_sessions_search_changed", "account", "UPDATE remote_sessions SET account = 'root' WHERE id = :remote",
        [("remote_session", "remote", False)],
    ),
    Case(
        "remote_sessions_search_changed", "reason",
        "UPDATE remote_sessions SET reason = 'Disk full' WHERE id = :remote",
        [("remote_session", "remote", False)],
    ),
    Case(
        "remote_sessions_search_changed", "ended",
        "UPDATE remote_sessions SET ended_at = now(), end_reason = 'closed' WHERE id = :remote",
        [("remote_session", "remote", False)],
    ),
    Case(
        "approvals_search_added", "insert",
        "INSERT INTO approvals (id, tool_call_id, step, server_id, server_name, command, risk_class, request_hash)"
        " VALUES (:new, :call, 2, :server, 'web-01', 'df -h', 'change', '\\x'::bytea)",
        [("proposal_and_session", "call", False)],
    ),
    Case(
        "approvals_search_removed", "delete", "DELETE FROM approvals WHERE id = :approval",
        [("proposal", "call", False)],
    ),
    Case(
        "approvals_search_changed", "expired",
        "UPDATE approvals SET state = 'expired', decided_at = now() WHERE id = :approval",
        [("proposal", "call", False)],
    ),
    Case(
        "approvals_search_changed", "rejected",
        "UPDATE approvals SET state = 'rejected', rejected_by_id = :person, reason = 'Not now', decided_at = now()"
        " WHERE id = :approval",
        [("proposal", "call", False)],
    ),
    Case(
        "approvals_search_moved", "server-gone", "UPDATE approvals SET server_id = NULL WHERE id = :approval",
        [("proposal", "call", True)],
    ),
    Case(
        "tool_calls_search_changed", "state", "UPDATE tool_calls SET state = 'run' WHERE id = :call",
        [("proposal", "call", False)],
    ),
    Case(
        "tool_calls_search_changed", "detail", "UPDATE tool_calls SET detail = 'approved' WHERE id = :call",
        [("proposal", "call", False)],
    ),
    Case(
        "secrets_search_added", "insert", "INSERT INTO secrets (id, name, type) VALUES (:new, 'mail', 'password')",
        [("secret", "new", False)],
    ),
    Case(
        "secrets_search_added", "delete", "DELETE FROM secrets WHERE id = :secret", [("secret", "secret", False)],
    ),
    Case(
        "secrets_search_changed", "name", "UPDATE secrets SET name = 'db-main' WHERE id = :secret",
        [("secret", "secret", False)],
    ),
    Case(
        "secrets_search_changed", "description", "UPDATE secrets SET description = 'Main' WHERE id = :secret",
        [("secret", "secret", False)],
    ),
    Case(
        "secrets_search_changed", "type", "UPDATE secrets SET type = 'api_token' WHERE id = :secret",
        [("secret", "secret", False)],
    ),
    Case(
        "secrets_search_changed", "variable", "UPDATE secrets SET env_var = 'DB_PASSWORD' WHERE id = :secret",
        [("secret", "secret", False)],
    ),
    Case(
        "secrets_search_moved", "group-to-platform", "UPDATE secrets SET server_group_id = NULL WHERE id = :secret",
        [("secret", "secret", True)],
    ),
    Case(
        "users_search_added", "insert",
        "INSERT INTO users (id, email, name, password_changed_at) VALUES (:new, 'cat@example.com', 'Cat', now())",
        [("user", "new", False)],
    ),
    Case(
        "users_search_added", "delete", "DELETE FROM users WHERE id = :bare_person", [("user", "bare_person", False)],
    ),
    Case(
        "users_search_changed", "name", "UPDATE users SET name = 'Anna' WHERE id = :person",
        [("user", "person", False)],
    ),
    Case(
        "users_search_changed", "email", "UPDATE users SET email = 'anna@example.com' WHERE id = :person",
        [("user", "person", False)],
    ),
    Case(
        "users_search_changed", "platform-role", "UPDATE users SET platform_role = 'auditor' WHERE id = :person",
        [("user", "person", False)],
    ),
    Case(
        "users_search_changed", "disabled", "UPDATE users SET disabled_at = now() WHERE id = :person",
        [("user", "person", False)],
    ),
    Case(
        "role_grants_search_added", "insert",
        "INSERT INTO role_grants (id, user_id, server_group_id, role) VALUES (:new, :person, :other_group, 'operator')",
        [("user", "person", False)],
    ),
    Case(
        "role_grants_search_added", "delete", "DELETE FROM role_grants WHERE id = :grant",
        [("user", "person", False)],
    ),
    Case(
        "role_grants_search_changed", "role",
        "UPDATE role_grants SET role = 'operator', manage_playbooks = false, manage_secrets = false WHERE id = :grant",
        [("user", "person", False)],
    ),
]


async def triggers() -> dict[str, str]:
    """The triggers of the two functions and their tables, those TimescaleDB copies to its chunks aside."""
    async with owner_session() as session:
        rows = await session.execute(
            text(
                "SELECT t.tgname, c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
                " JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid"
                " WHERE n.nspname = 'public' AND p.proname = ANY(:functions)"
            ),
            {"functions": list(FUNCTIONS)},
        )
        return {trigger: table for trigger, table in rows}


@pytest.mark.parametrize("case", CASES, ids=[f"{case.trigger}-{case.what}" for case in CASES])
async def test_a_change_adds_exactly_its_rows(items, case: Case):
    await as_role(case.sql, {name: item for name, item in items.items() if f":{name}" in case.sql})
    assert await outbox() == [(entity, str(items[name]), hide) for entity, name, hide in case.rows]


async def test_an_audit_event_adds_its_own_row(clean_search):
    event = await put_event()
    assert await outbox() == [("audit_event", str(event.seq), False)]


async def test_every_trigger_has_a_case(database_at_head):
    assert set(await triggers()) == {case.trigger for case in CASES} | {"audit_log_search_added"}


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE servers SET host_key = 'ssh-ed25519 AAAA', host_key_pinned_at = now() WHERE id = :server",
        "UPDATE kb_entries SET search = to_tsvector('nginx') WHERE id = :entry",
        "UPDATE users SET failed_attempts = 3 WHERE id = :person",
        "UPDATE remote_sessions SET recording_bytes = 4096 WHERE id = :remote",
    ],
    ids=["host-key", "search-vector", "failed-attempts", "recording-bytes"],
)
async def test_a_change_that_no_document_shows_adds_no_row(items, sql: str):
    changed = await as_role(f"{sql} RETURNING id", {name: item for name, item in items.items() if f":{name}" in sql})
    assert changed is not None
    assert await outbox() == []


async def test_a_tool_call_without_an_approval_adds_no_row(items):
    call = await make_tool_call(items["person"], session_id=items["session"])
    changed = await as_role("UPDATE tool_calls SET state = 'run' WHERE id = :id RETURNING id", {"id": call})
    assert changed == call
    assert await outbox() == []


async def test_a_deleted_server_notes_its_entries_and_hides_its_proposals(items):
    await as_role("DELETE FROM servers WHERE id = :server", {"server": items["server"]})
    # Its tag, its link and its proposal go by cascade. Their order is PostgreSQL's.
    assert set(await outbox()) == {
        ("server", str(items["server"]), False),
        ("kb_entry", str(items["entry"]), False),
        ("proposal", str(items["call"]), True),
    }


async def test_a_bulk_update_notes_each_row(items):
    await as_role("UPDATE servers SET role = 'cache'")
    assert sorted(await outbox()) == sorted(("server", str(items[name]), False) for name in ("server", "bare_server"))


async def test_a_rolled_back_change_leaves_no_row(items):
    async with owner_session() as session:
        await session.execute(text("UPDATE servers SET role = 'cache'"))
        assert await session.scalar(text("SELECT count(*) FROM search_outbox")) == 2
        await session.rollback()
    assert await outbox() == []


@pytest.mark.parametrize(
    ("role", "sql", "row"),
    [
        (API_ROLE, "UPDATE servers SET name = 'edge-01' WHERE id = :server", ("server_and_linked", "server", False)),
        (
            GATEWAY_ROLE,
            "UPDATE tool_calls SET state = 'run', finished_at = now() WHERE id = :call",
            ("proposal", "call", False),
        ),
        (AGENT_ROLE, "UPDATE agent_sessions SET title = 'Disk full' WHERE id = :session",
         ("agent_session", "session", False)),
    ],
    ids=["api", "gateway", "agent"],
)
async def test_each_service_role_writes_through_the_trigger_without_a_right_on_the_outbox(items, role, sql, row):
    await as_role(sql, {name: item for name, item in items.items() if f":{name}" in sql}, role)
    entity, name, hide = row
    assert await outbox() == [(entity, str(items[name]), hide)]
    async with owner_session() as session:
        rights = await session.execute(
            text(
                "SELECT has_table_privilege(:role, 'search_outbox', 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE'),"
                " has_any_column_privilege(:role, 'search_outbox', 'SELECT, INSERT, UPDATE'),"
                " has_function_privilege(:role, 'search_outbox_add()', 'EXECUTE'),"
                " has_function_privilege(:role, 'search_outbox_add_call()', 'EXECUTE')"
            ),
            {"role": role},
        )
        assert tuple(rights.one()) == (False, False, False, False)


async def test_the_functions_run_as_their_owner_with_a_fixed_search_path(database_at_head):
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT proname, prosecdef, proconfig FROM pg_proc WHERE proname = ANY(:functions) ORDER BY proname"),
            {"functions": list(FUNCTIONS)},
        )
        assert [tuple(row) for row in rows] == [
            (name, True, ["search_path=pg_catalog, public, pg_temp"]) for name in FUNCTIONS
        ]


async def test_every_table_the_indexer_reads_has_a_trigger(database_at_head):
    async with owner_session() as session:
        read = set(
            await session.scalars(
                text(
                    "SELECT DISTINCT c.relname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN LATERAL aclexplode(a.attacl) x"
                    " WHERE n.nspname = 'public' AND x.privilege_type = 'SELECT'"
                    " AND x.grantee = (SELECT oid FROM pg_roles WHERE rolname = :role)"
                ),
                {"role": INDEXER_ROLE},
            )
        )
    assert UNTRIGGERED.keys() <= read
    assert read - UNTRIGGERED.keys() == set((await triggers()).values())
