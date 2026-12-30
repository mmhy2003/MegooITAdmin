"""The gateway's read tools over MCP (PRD §7.1): a real MCP client calls the app over HTTP, as an agent session of an
Owner, an Admin of staging only and an Operator of staging only. Each person reads only the servers they see; a hidden
server and a missing one answer alike; no answer holds a server's address, port, account or key."""

import json

import pytest
from agents_helpers import make_write_up, proposing
from approvals_helpers import as_role
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import TEST_KEY, call, gateway_settings, make_inventory, mcp_client, running
from sqlalchemy import select
from vault_helpers import make_secret

from app.agents.models import ToolCall
from app.gateway import tokens
from app.gateway.main import create_app
from app.gateway.tools import TOOLS

HIDDEN_KEYS = {"address", "port", "connection_settings", "host_key"}


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    inventory = await make_inventory()
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


async def call_as(url: str, token: str, name: str, arguments: dict | None = None):
    async with mcp_client(url, token) as session:
        return await call(session, name, arguments)


def names(answer: dict) -> list[str]:
    return [server["name"] for server in answer["servers"]]


@pytest.mark.parametrize(
    ("person", "expected"),
    [("owner", ["db-1", "web-1"]), ("admin", ["web-1"]), ("operator", ["web-1"])],
)
async def test_list_servers_shows_each_person_the_servers_they_see(world, person, expected):
    url, inventory = world

    is_error, answer = await call_as(url, getattr(inventory, f"{person}_token"), "list_servers", {})

    assert not is_error
    assert names(answer) == expected
    assert answer["truncated"] is False


async def test_list_servers_answers_the_fields_of_a_server_and_never_its_address(world):
    url, inventory = world

    _, answer = await call_as(url, inventory.owner_token, "list_servers")

    web = next(server for server in answer["servers"] if server["name"] == "web-1")
    assert web == {
        "id": str(inventory.staging.id),
        "name": "web-1",
        "group": "staging",
        "os": "linux",
        "role": "web",
        "tags": ["eu", "nginx"],
        "state": "reachable",
        "reason": None,
        "since": web["since"],
        "last_sample_at": web["last_sample_at"],
        "host_key_state": "not_pinned",
    }
    assert web["since"].endswith("Z") and web["last_sample_at"].endswith("Z")
    text = json.dumps(answer)
    assert "10.20.30.4" not in text
    assert not HIDDEN_KEYS & set(web)


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"group": "STAGING"}, ["web-1"]),
        ({"group": "production"}, ["db-1"]),
        ({"group": "nowhere"}, []),
        ({"tags": ["EU"]}, ["db-1", "web-1"]),
        ({"tags": ["eu", "nginx"]}, ["web-1"]),
        ({"tags": ["eu", "missing"]}, []),
        ({"os": "windows"}, ["db-1"]),
        ({"state": "reachable"}, ["web-1"]),
        ({"state": "unreachable"}, ["db-1"]),
        ({"state": "not_monitored"}, []),
    ],
)
async def test_list_servers_filters(world, arguments, expected):
    url, inventory = world

    _, answer = await call_as(url, inventory.owner_token, "list_servers", arguments)

    assert names(answer) == expected


async def test_list_servers_filters_a_group_by_its_id(world):
    url, inventory = world

    _, answer = await call_as(
        url, inventory.owner_token, "list_servers", {"group": str(inventory.production.server_group_id)}
    )

    assert names(answer) == ["db-1"]


async def test_a_staging_person_filtering_on_production_sees_nothing(world):
    url, inventory = world

    _, answer = await call_as(url, inventory.operator_token, "list_servers", {"group": "production"})

    assert answer["servers"] == []


@pytest.mark.parametrize("ref", ["web-1", "WEB-1", "id"])
async def test_get_server_by_name_in_any_case_or_by_id(world, ref):
    url, inventory = world
    ref = str(inventory.staging.id) if ref == "id" else ref

    is_error, answer = await call_as(url, inventory.admin_token, "get_server", {"server": ref})

    assert not is_error
    assert answer["id"] == str(inventory.staging.id)
    assert (answer["name"], answer["group"], answer["tags"]) == ("web-1", "staging", ["eu", "nginx"])


async def test_get_server_holds_no_address_port_account_or_key(world):
    url, inventory = world

    _, answer = await call_as(url, inventory.owner_token, "get_server", {"server": "db-1"})

    assert not HIDDEN_KEYS & set(answer)
    assert inventory.production.address not in json.dumps(answer)


async def test_get_server_without_samples_has_an_empty_latest(world):
    url, inventory = world

    _, answer = await call_as(url, inventory.owner_token, "get_server", {"server": "web-1"})

    assert answer["latest"] == {
        "time": None,
        "cpu": None,
        "mem": None,
        "load": None,
        "disk": None,
        "rx": None,
        "tx": None,
    }


@pytest.mark.parametrize("ref", ["db-1", "id", "nothing-here", "00000000-0000-4000-8000-000000000000"])
async def test_a_hidden_server_and_a_missing_one_answer_alike(world, ref):
    url, inventory = world
    ref = str(inventory.production.id) if ref == "id" else ref

    is_error, answer = await call_as(url, inventory.operator_token, "get_server", {"server": ref})

    assert (is_error, answer) == (True, {"error": "server_not_found"})


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_server", {"server": 5}),
        ("get_server", {}),
        ("get_server", {"server": "web-1", "extra": 1}),
        ("list_servers", {"os": "solaris"}),
        ("list_servers", {"tags": ["x" * 33]}),
    ],
)
async def test_invalid_arguments_are_refused(world, name, arguments):
    url, inventory = world

    is_error, answer = await call_as(url, inventory.owner_token, name, arguments)

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


async def test_an_unknown_tool_is_refused(world):
    url, inventory = world

    is_error, answer = await call_as(url, inventory.owner_token, "format_disk", {})

    assert (is_error, answer) == (True, {"error": "unknown_tool"})


async def test_each_purpose_lists_its_own_tools(world):
    url, inventory = world
    await make_write_up(inventory.admin_session)

    listed = {}
    for purpose in tokens.PURPOSES:
        async with mcp_client(url, tokens.make(TEST_KEY, inventory.admin_session, purpose)) as session:
            listed[purpose] = {tool.name for tool in (await session.list_tools()).tools}

    assert listed == {
        "agent": set(TOOLS),
        "platform": {"recall"},
        "write_up": {"kb_search", "kb_read", "kb_write", "resolution_worked"},
    }
    assert "resolution_worked" not in TOOLS


async def test_a_write_up_token_searches_the_knowledge_base_as_the_agent(world):
    url, inventory = world
    await make_write_up(inventory.admin_session)
    token = tokens.make(TEST_KEY, inventory.admin_session, "write_up")

    is_error, _ = await call_as(url, token, "kb_search", {"query": "disk full"})

    assert not is_error
    [event] = await events("tool_call.run")
    assert (event.actor_type, event.on_behalf_of_id) == ("agent", str(inventory.admin))


async def test_a_write_up_token_cannot_propose(world):
    url, inventory = world
    await make_write_up(inventory.admin_session)
    token = tokens.make(TEST_KEY, inventory.admin_session, "write_up")
    [proposal] = proposing("uptime")["tool_calls"]

    is_error, answer = await call_as(url, token, proposal["name"], proposal["arguments"] | {"servers": ["web-1"]})

    assert (is_error, answer) == (True, {"error": "unknown_tool"})
    assert await as_role("SELECT count(*) FROM tool_calls") == 0
    assert await as_role("SELECT count(*) FROM approvals") == 0


async def test_a_call_with_a_platform_token_is_the_gateways_own_on_behalf_of_the_person(world):
    url, inventory = world
    token = tokens.make(TEST_KEY, inventory.admin_session, "platform")

    is_error, answer = await call_as(url, token, "list_servers", {})

    assert (is_error, answer) == (True, {"error": "unknown_tool"})
    [event] = await events("tool_call.failed")
    assert (event.actor_type, event.actor_name) == ("system", "gateway")
    assert event.on_behalf_of_id == str(inventory.admin)
    assert event.context == {"agent_session_id": str(inventory.admin_session)}


@pytest.fixture
async def vault_world(clean_vault, gateway_sessions):
    """The world with secrets: a platform secret allowed on both servers, a group secret allowed on production only,
    a secret without an environment variable and a secret with only a tool grant."""
    inventory = await make_inventory()
    shared = await make_secret("deploy-key", type="ssh_key", env_var="DEPLOY_KEY")
    prod_only = await make_secret("db-pass", inventory.production.server_group_id, env_var="DB_PASS")
    no_env = await make_secret("no-env", type="password")
    tool_only = await make_secret("tool-only", env_var="TOOL_ONLY")
    await as_role("UPDATE secrets SET description = 'Deploys the web app' WHERE id = :id", {"id": shared})
    for secret, server in [
        (shared, inventory.staging.id),
        (shared, inventory.production.id),
        (prod_only, inventory.production.id),
        (no_env, inventory.staging.id),
    ]:
        await as_role(
            "INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :secret, :server)",
            {"secret": secret, "server": server},
        )
    await as_role(
        "INSERT INTO secret_grants (id, secret_id, tool) VALUES (gen_random_uuid(), :secret, 'run_command')",
        {"secret": tool_only},
    )
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


async def test_tools_list_names_the_read_tools_and_the_server_tools_each_with_a_schema(vault_world):
    url, inventory = vault_world

    async with mcp_client(url, inventory.owner_token) as session:
        listed = (await session.list_tools()).tools

    assert {tool.name for tool in listed} == {
        "list_servers",
        "get_server",
        "query_metrics",
        "list_secrets",
        "run_command",
        "read_file",
        "write_file",
        "read_logs",
        "list_processes",
        "kb_search",
        "kb_read",
        "kb_write",
    }
    assert all(tool.input_schema["type"] == "object" for tool in listed)
    # An agent learns from the description that a search also finds summaries, and whose.
    [kb_search] = [tool for tool in listed if tool.name == "kb_search"]
    assert "the summaries of earlier sessions that the person you work for may read" in kb_search.description


async def test_list_secrets_shows_a_staging_person_only_their_servers(vault_world):
    url, inventory = vault_world

    is_error, answer = await call_as(url, inventory.operator_token, "list_secrets", {})

    assert not is_error
    assert answer == {
        "secrets": [
            {
                "name": "deploy-key",
                "description": "Deploys the web app",
                "type": "ssh_key",
                "env_var": "DEPLOY_KEY",
                "servers": ["web-1"],
            }
        ]
    }


async def test_list_secrets_shows_the_owner_every_server_a_secret_is_allowed_on(vault_world):
    url, inventory = vault_world

    _, answer = await call_as(url, inventory.owner_token, "list_secrets")

    assert answer["secrets"] == [
        {"name": "db-pass", "description": None, "type": "password", "env_var": "DB_PASS", "servers": ["db-1"]},
        {
            "name": "deploy-key",
            "description": "Deploys the web app",
            "type": "ssh_key",
            "env_var": "DEPLOY_KEY",
            "servers": ["db-1", "web-1"],
        },
    ]


async def test_list_secrets_narrows_to_one_server(vault_world):
    url, inventory = vault_world

    _, answer = await call_as(url, inventory.owner_token, "list_secrets", {"server": "WEB-1"})

    assert [(s["name"], s["servers"]) for s in answer["secrets"]] == [("deploy-key", ["web-1"])]


async def test_list_secrets_on_a_hidden_server_is_refused_and_recorded_blocked(vault_world):
    url, inventory = vault_world

    is_error, answer = await call_as(url, inventory.admin_token, "list_secrets", {"server": "db-1"})

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    async with owner_session() as session:
        [row] = (await session.scalars(select(ToolCall))).all()
    assert (row.tool, row.state, row.detail) == ("list_secrets", "blocked", "not_visible")


async def test_list_secrets_on_a_missing_server_is_refused(vault_world):
    url, inventory = vault_world

    is_error, answer = await call_as(url, inventory.owner_token, "list_secrets", {"server": "nothing-here"})

    assert (is_error, answer) == (True, {"error": "server_not_found"})


def keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in keys(item)}
    return set()


async def test_no_answer_of_a_read_tool_holds_a_value(vault_world):
    url, inventory = vault_world
    calls = [
        ("list_servers", {}),
        ("get_server", {"server": "web-1"}),
        ("query_metrics", {"server": "web-1", "metrics": ["cpu.used_percent"], "last": "1h"}),
        ("list_secrets", {}),
    ]

    async with mcp_client(url, inventory.owner_token) as session:
        answers = [await call(session, name, arguments) for name, arguments in calls]

    assert [is_error for is_error, _ in answers] == [False] * 4
    assert answers[3][1]["secrets"]
    assert not [key for _, answer in answers for key in keys(answer) if key.lower().endswith("value")]
