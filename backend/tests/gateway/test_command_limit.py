"""The command limit end to end: a real MCP client calls the gateway as an Admin of staging, in an agent session on a
profile with max_commands, and an allowlisted uptime runs without a person. Every proposal the session made since the
person's last message counts, whatever its outcome; a proposal past the limit is refused and recorded failed."""

from uuid import UUID

import pytest
from agents_helpers import add_row, make_profile, make_session
from approvals_helpers import make_allowlist_entry
from conftest import owner_session
from gateway_helpers import (
    TEST_KEY,
    call,
    fake_server_in,
    gateway_with_executor,
    make_agent_session,
    make_inventory,
    mcp_client,
)
from sqlalchemy import select

from app.agents.models import ToolCall
from app.gateway import tokens

ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
UPTIME = {**ASKED, "servers": ["app-1"], "command": "uptime"}
ASK = ("user", {"text": "Run uptime."})


@pytest.fixture
async def world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    server = await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    await make_allowlist_entry(server.id, "uptime", inventory.owner)
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory


async def session_on(inventory, max_commands: int | None) -> UUID:
    """An agent session of the Admin on a new profile with the limit, with the person's one message."""
    return await make_session(inventory.admin, await make_profile(max_commands=max_commands), ASK)


async def calls(url: str, session_id: UUID, *named: tuple[str, dict]) -> list[tuple[bool, dict]]:
    async with mcp_client(url, tokens.make(TEST_KEY, session_id)) as session:
        return [await call(session, name, arguments) for name, arguments in named]


async def tool_calls(session_id: UUID) -> list[ToolCall]:
    async with owner_session() as session:
        query = select(ToolCall).where(ToolCall.session_id == session_id).order_by(ToolCall.created_at)
        return list((await session.scalars(query)).all())


def ran(answer: tuple[bool, dict]) -> bool:
    is_error, body = answer
    return not is_error and body["outcome"] == "run"


async def test_the_call_past_max_commands_is_refused_and_recorded(world):
    url, inventory = world
    session_id = await session_on(inventory, 2)

    first, second, third = await calls(url, session_id, *[("run_command", UPTIME)] * 3)

    assert ran(first) and ran(second)
    assert third == (True, {"error": "max_commands"})
    rows = await tool_calls(session_id)
    assert len(rows) == 3
    assert (rows[-1].tool, rows[-1].state, rows[-1].detail) == ("run_command", "failed", "max_commands")


async def test_the_count_starts_again_after_the_persons_next_message(world):
    url, inventory = world
    session_id = await session_on(inventory, 1)

    [first] = await calls(url, session_id, ("run_command", UPTIME))
    await add_row(session_id, "user", {"text": "Again."}, user_id=inventory.admin)
    [second] = await calls(url, session_id, ("run_command", UPTIME))

    assert ran(first) and ran(second)


async def test_every_proposal_tool_counts(world):
    url, inventory = world
    session_id = await session_on(inventory, 1)

    _, refused = await calls(
        url, session_id, ("read_file", {**ASKED, "server": "db-1", "path": "/etc/hostname"}), ("run_command", UPTIME)
    )

    assert refused == (True, {"error": "max_commands"})


async def test_read_tools_do_not_count(world):
    url, inventory = world
    session_id = await session_on(inventory, 1)

    *_, answer = await calls(url, session_id, ("list_servers", {}), ("list_servers", {}), ("run_command", UPTIME))

    assert ran(answer)


async def test_no_limit_without_one_or_without_a_profile(world):
    url, inventory = world
    unlimited = await session_on(inventory, None)
    no_profile = await make_agent_session(inventory.admin)

    for session_id in (unlimited, no_profile):
        answers = await calls(url, session_id, *[("run_command", UPTIME)] * 4)
        assert all(ran(answer) for answer in answers), answers
