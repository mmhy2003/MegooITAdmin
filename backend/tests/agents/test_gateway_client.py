"""The worker's client of the gateway: the MCP SDK over HTTP with the session token. It lists the tools as the model's
function definitions, and a call gives its error flag, its decoded answer and the tool_calls row it wrote. A refused
token or a gateway that does not answer is GatewayUnavailable."""

import socket
from uuid import UUID

import pytest
from conftest import owner_session
from gateway_helpers import gateway_settings, make_inventory, running
from mcp.types import Tool
from sqlalchemy import select

from app.agents.gateway_client import GatewayUnavailable, ToolAnswer, connect, tool_definitions
from app.agents.models import ToolCall
from app.gateway.main import create_app


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    inventory = await make_inventory()
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


def test_tools_become_function_definitions_sorted_by_name():
    schema = {"type": "object", "properties": {"server": {"type": "string"}}, "required": ["server"]}
    tools = [
        Tool(name="list_servers", description="List the servers.", input_schema={"type": "object", "properties": {}}),
        Tool(name="get_server", description="One server.", input_schema=schema),
    ]

    assert tool_definitions(tools) == [
        {"type": "function", "function": {"name": "get_server", "description": "One server.", "parameters": schema}},
        {
            "type": "function",
            "function": {
                "name": "list_servers",
                "description": "List the servers.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]


async def test_the_gateway_gives_its_nine_tools(world):
    url, inventory = world

    async with connect(url, inventory.owner_token) as gateway:
        definitions = await gateway.tools()

    assert len(definitions) == 9
    assert all(d["type"] == "function" and d["function"]["parameters"]["type"] == "object" for d in definitions)
    names = [d["function"]["name"] for d in definitions]
    assert names == sorted(names)
    assert "list_servers" in names and "run_command" in names


async def test_a_call_gives_its_answer_and_its_row(world):
    url, inventory = world

    async with connect(url, inventory.owner_token) as gateway:
        answer = await gateway.call("list_servers", {})

    async with owner_session() as session:
        [row] = (await session.scalars(select(ToolCall))).all()
    assert isinstance(answer, ToolAnswer)
    assert answer.is_error is False
    assert sorted(s["name"] for s in answer.answer["servers"]) == ["db-1", "web-1"]
    assert answer.tool_call_id == row.id
    assert isinstance(answer.tool_call_id, UUID)


async def test_a_refusal_is_an_error_answer(world):
    url, inventory = world

    async with connect(url, inventory.owner_token) as gateway:
        answer = await gateway.call("get_server", {"server": "nope"})

    assert answer.is_error is True
    assert answer.answer == {"error": "server_not_found"}


async def test_a_wrong_token_is_unavailable(world):
    url, _ = world

    with pytest.raises(GatewayUnavailable):
        async with connect(url, "not-a-token"):
            pass


async def test_a_closed_port_is_unavailable():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    with pytest.raises(GatewayUnavailable):
        async with connect(f"http://127.0.0.1:{port}", "any-token"):
            pass


async def test_the_callers_own_failure_comes_out_unwrapped(world):
    url, inventory = world

    with pytest.raises(LookupError, match="mine"):
        async with connect(url, inventory.owner_token):
            raise LookupError("mine")
