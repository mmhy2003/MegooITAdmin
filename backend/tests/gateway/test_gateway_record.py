"""Every tool call is recorded (PRD §8.1): one tool_calls row and one audit event, written in one transaction before
the agent gets its answer. The agent is the actor and the person is on_behalf_of; an event holds the tool, the checked
arguments and counts, never the data that was read. A call whose record cannot be written gets no answer."""

import json

import pytest
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import call, gateway_settings, make_inventory, mcp_client, running
from sqlalchemy import select

from app.agents.models import ToolCall
from app.audit import AuditChainBusy
from app.gateway.main import create_app


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    inventory = await make_inventory()
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


async def call_as_admin(world, name: str, arguments: dict | None = None):
    url, inventory = world
    async with mcp_client(url, inventory.admin_token) as session:
        return await call(session, name, arguments)


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list((await session.scalars(select(ToolCall).order_by(ToolCall.created_at))).all())


def assert_agent_event(event, inventory, row: ToolCall) -> None:
    assert (event.actor_type, event.actor_id, event.actor_name) == ("agent", str(inventory.admin_session), "probe")
    assert event.actor_details == {
        "session": str(inventory.admin_session),
        "profile": "probe",
        "model": "probe-model",
    }
    assert (event.on_behalf_of_id, event.on_behalf_of_name) == (str(inventory.admin), "admin@example.com")
    assert event.context["agent_session_id"] == str(inventory.admin_session)
    assert event.context["tool_call_id"] == str(row.id)
    assert event.risk_class == "platform_read"
    assert str(event.source_ip) == "127.0.0.1"


async def test_a_call_that_runs_writes_its_row_and_its_event(world):
    _, inventory = world

    is_error, _ = await call_as_admin(world, "get_server", {"server": "web-1"})

    assert not is_error
    [row] = await tool_calls()
    assert (row.session_id, row.tool, row.state, row.risk_class) == (
        inventory.admin_session,
        "get_server",
        "run",
        "platform_read",
    )
    assert row.arguments == {"server": "web-1"}
    assert row.detail is None
    assert row.finished_at is not None
    [event] = await events("tool_call.run")
    assert_agent_event(event, inventory, row)
    assert event.result == "success"
    assert event.context["server_group_id"] == str(inventory.staging.server_group_id)
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(inventory.staging.id), "web-1")
    assert event.result_detail == {
        "tool": "get_server",
        "arguments": {"server": "web-1"},
        "servers": 1,
        "truncated": False,
    }


async def test_list_servers_records_counts_and_no_server_data(world):
    _, inventory = world

    await call_as_admin(world, "list_servers", {"tags": ["eu"]})

    [row] = await tool_calls()
    assert (row.tool, row.state, row.arguments) == ("list_servers", "run", {"tags": ["eu"]})
    [event] = await events("tool_call.run")
    assert_agent_event(event, inventory, row)
    assert event.target_type is None
    assert "server_group_id" not in event.context
    assert event.result_detail == {
        "tool": "list_servers",
        "arguments": {"tags": ["eu"]},
        "servers": 1,
        "truncated": False,
    }
    assert "10.20.30" not in json.dumps(event.result_detail)


async def test_a_hidden_server_is_recorded_blocked(world):
    _, inventory = world

    is_error, answer = await call_as_admin(world, "get_server", {"server": "db-1"})

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    [row] = await tool_calls()
    assert (row.state, row.detail, row.arguments) == ("blocked", "not_visible", {"server": "db-1"})
    [event] = await events("tool_call.blocked")
    assert_agent_event(event, inventory, row)
    assert event.result == "failure"
    assert event.result_detail == {
        "tool": "get_server",
        "reason": "not_visible",
        "server_id": str(inventory.production.id),
    }
    assert (event.target_type, event.target_id) == ("server", str(inventory.production.id))
    assert event.context["server_group_id"] == str(inventory.production.server_group_id)
    assert await events("tool_call.run") == []


async def test_a_missing_server_is_recorded_failed(world):
    _, inventory = world

    is_error, answer = await call_as_admin(world, "get_server", {"server": "nothing-here"})

    assert (is_error, answer) == (True, {"error": "server_not_found"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", "server_not_found")
    [event] = await events("tool_call.failed")
    assert_agent_event(event, inventory, row)
    assert event.result == "failure"
    assert event.result_detail == {"tool": "get_server", "reason": "server_not_found"}
    assert event.target_type is None
    assert await events("tool_call.blocked") == []


async def test_invalid_arguments_keep_the_arguments_in_the_row_and_only_their_names_in_the_event(world):
    _, inventory = world
    sent = {"server": 5, "secret_note": "do-not-copy-this"}

    is_error, answer = await call_as_admin(world, "get_server", sent)

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})
    [row] = await tool_calls()
    assert (row.state, row.detail, row.arguments) == ("failed", "invalid_arguments", sent)
    [event] = await events("tool_call.failed")
    assert_agent_event(event, inventory, row)
    assert event.result_detail == {
        "tool": "get_server",
        "reason": "invalid_arguments",
        "arguments": ["secret_note", "server"],
    }
    assert "do-not-copy-this" not in json.dumps(event.result_detail)


async def test_an_unknown_tool_writes_an_event_and_no_row(world):
    _, inventory = world

    is_error, answer = await call_as_admin(world, "format_disk", {"device": "/dev/sda"})

    assert (is_error, answer) == (True, {"error": "unknown_tool"})
    assert await tool_calls() == []
    [event] = await events("tool_call.failed")
    assert event.actor_type == "agent"
    assert event.on_behalf_of_id == str(inventory.admin)
    assert event.risk_class is None
    assert "tool_call_id" not in event.context
    assert event.context["agent_session_id"] == str(inventory.admin_session)
    assert event.result_detail == {"tool": "format_disk", "reason": "unknown_tool"}


async def test_a_record_that_cannot_be_written_gives_no_answer(world, monkeypatch):
    async def busy(session, event):
        raise AuditChainBusy("the audit chain stayed locked")

    monkeypatch.setattr("app.gateway.dispatch.record", busy)

    is_error, answer = await call_as_admin(world, "get_server", {"server": "web-1"})

    assert (is_error, answer) == (True, {"error": "record_failed"})
    assert await tool_calls() == []
    assert await events("tool_call.run") == []
