"""Each tool result names its tool_calls row in its _meta, so the worker can link the transcript to the record: a real
MCP client calls the gateway over HTTP. A call that writes no row (an unknown tool) names none."""

import asyncio
from uuid import UUID

import pytest
from approvals_helpers import decide
from conftest import owner_session
from gateway_helpers import (
    fake_server_in,
    gateway_settings,
    gateway_with_executor,
    make_inventory,
    mcp_client,
    running,
)
from sqlalchemy import select
from test_run_command import ASKED, pending

from app.agents.models import ToolCall
from app.gateway.main import META_KEY, create_app


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    inventory = await make_inventory()
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


@pytest.fixture
async def run_world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory


async def result_of(url: str, token: str, name: str, arguments: dict | None = None):
    async with mcp_client(url, token) as session:
        return await session.call_tool(name, arguments)


async def the_row() -> ToolCall:
    async with owner_session() as session:
        [row] = (await session.scalars(select(ToolCall))).all()
        return row


def test_the_key_is_namespaced():
    assert META_KEY == "megooitadmin/tool_call_id"


async def test_list_servers_names_its_row(world):
    url, inventory = world

    result = await result_of(url, inventory.owner_token, "list_servers", {})

    row = await the_row()
    assert not result.is_error
    assert UUID(result.meta[META_KEY]) == row.id
    assert row.state == "run"


@pytest.mark.parametrize(
    ("name", "arguments", "state"),
    [("get_server", {"server": "db-1"}, "blocked"), ("get_server", {"server": 5}, "failed")],
)
async def test_a_blocked_or_invalid_call_names_its_row(world, name, arguments, state):
    url, inventory = world

    result = await result_of(url, inventory.admin_token, name, arguments)

    row = await the_row()
    assert result.is_error
    assert UUID(result.meta[META_KEY]) == row.id
    assert row.state == state


async def test_an_unknown_tool_names_none(world):
    url, inventory = world

    result = await result_of(url, inventory.owner_token, "format_disk", {})

    assert result.is_error
    assert META_KEY not in (result.meta or {})
    async with owner_session() as session:
        assert (await session.scalars(select(ToolCall))).all() == []


async def test_a_rejected_run_command_names_its_row(run_world):
    url, inventory = run_world

    async with mcp_client(url, inventory.admin_token) as session:
        calling = asyncio.create_task(
            session.call_tool("run_command", {**ASKED, "servers": ["app-1"], "command": "echo no"})
        )
        [approval] = await pending(1)
        await decide(approval.id, "rejected", inventory.owner)
        result = await calling

    row = await the_row()
    assert result.is_error
    assert row.state == "rejected"
    assert UUID(result.meta[META_KEY]) == row.id
