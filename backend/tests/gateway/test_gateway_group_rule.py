"""The group rule in the gateway (MITA-48): a server of a group on the rule "listed" that does not list the session's
profile answers as a missing one, for every tool that names a server, and is left out of every list. The call is
recorded as blocked with the detail profile_not_allowed. The rule is read again at every call."""

from uuid import UUID

import pytest
from agents_helpers import make_profile
from approvals_helpers import as_role
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import call, gateway_settings, make_inventory, mcp_client, running
from sqlalchemy import select
from vault_helpers import make_secret

from app.agents.models import ToolCall
from app.gateway.main import create_app

WHY = {"reason": "See why", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
CALLS = [
    ("get_server", {}),
    ("query_metrics", {"metrics": ["cpu.used_percent"], "last": "1h"}),
    ("list_secrets", {}),
    ("run_command", {"command": "uptime", **WHY}),
    ("read_file", {"path": "/etc/hosts", "reason": WHY["reason"]}),
    ("write_file", {"path": "/tmp/file.txt", "content": "x\n", **WHY}),
    ("read_logs", {"source": {"kind": "journal"}, "reason": WHY["reason"]}),
    ("list_processes", {"reason": WHY["reason"]}),
]


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    """The Owner's session runs the profile `trusted`; staging lists no profile, production allows all."""
    inventory = await make_inventory()
    profile = await make_profile("trusted")
    await set_profile(inventory.owner, profile)
    await set_rule(inventory.staging.server_group_id, "listed")
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory, profile


async def set_profile(user_id: UUID, profile_id: UUID | None) -> None:
    await as_role(
        "UPDATE agent_sessions SET agent_profile_id = :profile WHERE user_id = :user",
        {"profile": profile_id, "user": user_id},
    )


async def set_rule(group_id: UUID, rule: str) -> None:
    await as_role("UPDATE server_groups SET agent_profile_rule = :rule WHERE id = :id", {"rule": rule, "id": group_id})


async def tick(group_id: UUID, profile_id: UUID) -> None:
    await as_role(
        "INSERT INTO server_group_agent_profiles (server_group_id, agent_profile_id) VALUES (:group, :profile)",
        {"group": group_id, "profile": profile_id},
    )


async def call_as_owner(url: str, inventory, name: str, arguments: dict | None = None):
    async with mcp_client(url, inventory.owner_token) as session:
        return await call(session, name, arguments)


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list((await session.scalars(select(ToolCall).order_by(ToolCall.created_at))).all())


@pytest.mark.parametrize(("name", "arguments"), CALLS)
async def test_a_server_of_a_closed_group_answers_as_missing_and_is_recorded_blocked(world, name, arguments):
    url, inventory, _ = world
    server = {"servers": ["web-1"]} if name == "run_command" else {"server": "web-1"}

    is_error, answer = await call_as_owner(url, inventory, name, {**server, **arguments})

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    [row] = await tool_calls()
    assert (row.tool, row.state, row.detail) == (name, "blocked", "profile_not_allowed")
    [event] = await events("tool_call.blocked")
    assert event.result_detail["reason"] == "profile_not_allowed"
    assert event.result_detail["server_id"] == str(inventory.staging.id)


async def test_list_servers_leaves_a_closed_group_out(world):
    url, inventory, _ = world

    _, answer = await call_as_owner(url, inventory, "list_servers", {})

    assert [server["name"] for server in answer["servers"]] == ["db-1"]


async def test_list_secrets_leaves_a_closed_group_out(world):
    url, inventory, _ = world
    for name, server in [("deploy-key", inventory.staging.id), ("db-password", inventory.production.id)]:
        secret = await make_secret(name, env_var=name.upper().replace("-", "_"))
        await as_role(
            "INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :secret, :server)",
            {"secret": secret, "server": server},
        )

    _, answer = await call_as_owner(url, inventory, "list_secrets", {})

    assert [(s["name"], s["servers"]) for s in answer["secrets"]] == [("db-password", ["db-1"])]


async def test_an_admin_sees_only_open_groups_they_see(world):
    url, inventory, profile = world
    await set_profile(inventory.admin, profile)

    async with mcp_client(url, inventory.admin_token) as session:
        _, answer = await call(session, "list_servers", {})

    assert answer["servers"] == []


async def test_ticking_the_profile_lets_the_next_call_answer(world):
    url, inventory, profile = world
    assert (await call_as_owner(url, inventory, "get_server", {"server": "web-1"}))[0] is True

    await tick(inventory.staging.server_group_id, profile)

    is_error, answer = await call_as_owner(url, inventory, "get_server", {"server": "web-1"})
    assert not is_error
    assert answer["name"] == "web-1"
    _, listed = await call_as_owner(url, inventory, "list_servers", {})
    assert [server["name"] for server in listed["servers"]] == ["db-1", "web-1"]


async def test_a_session_without_a_profile_sees_no_listed_group(world):
    url, inventory, profile = world
    await tick(inventory.staging.server_group_id, profile)
    await set_profile(inventory.owner, None)

    is_error, answer = await call_as_owner(url, inventory, "get_server", {"server": "web-1"})
    _, listed = await call_as_owner(url, inventory, "list_servers", {})

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    assert [server["name"] for server in listed["servers"]] == ["db-1"]
    [row, _] = await tool_calls()
    assert (row.state, row.detail) == ("blocked", "profile_not_allowed")


async def test_a_group_on_all_answers_as_before(world):
    url, inventory, _ = world

    is_error, answer = await call_as_owner(url, inventory, "get_server", {"server": "db-1"})

    assert not is_error
    assert answer["name"] == "db-1"
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("run", None)


async def test_a_hidden_server_keeps_the_detail_not_visible(world):
    url, inventory, profile = world
    await set_profile(inventory.admin, profile)

    async with mcp_client(url, inventory.admin_token) as session:
        is_error, answer = await call(session, "get_server", {"server": "db-1"})

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("blocked", "not_visible")
