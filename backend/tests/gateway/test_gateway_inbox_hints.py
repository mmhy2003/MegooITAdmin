"""The gateway says "look now" to the approvals inbox after the commit that records a proposal with approvals and
after the commits that end it, and at its start once it ended proposals a stop left pending. A call that asks no
approval says nothing, and a gateway without Valkey works all the same."""

import asyncio
import time

import httpx
import pytest
from approvals_helpers import approve, as_role, decide, make_allowlist_entry, make_tool_call, make_user
from conftest import owner_session
from gateway_helpers import call, fake_server_in, gateway_with_executor, make_inventory, mcp_client
from sqlalchemy import select

from app.agents.models import ToolCall
from app.approvals.models import Approval
from app.core.config import get_settings
from app.gateway.startup import end_interrupted

ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}


class Recorder:
    """Stands in for inbox_live.changed: when called, it reads the states of the tool calls from a session of its
    own, so it sees only what was committed."""

    def __init__(self) -> None:
        self.seen: list[list[str]] = []

    async def __call__(self, settings=None) -> None:
        async with owner_session() as session:
            states = (await session.scalars(select(ToolCall.state).order_by(ToolCall.state))).all()
        self.seen.append(list(states))


@pytest.fixture
def recorder(monkeypatch) -> Recorder:
    recorder = Recorder()
    monkeypatch.setattr("app.gateway.proposals.inbox_live.changed", recorder)
    monkeypatch.setattr("app.gateway.startup.inbox_live.changed", recorder)
    return recorder


@pytest.fixture
async def world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    first = await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory, first


async def run_command(url: str, token: str, arguments: dict) -> tuple[bool, dict]:
    async with mcp_client(url, token) as session:
        return await call(session, "run_command", {**ASKED, **arguments})


def start(url: str, token: str, command: str) -> asyncio.Task:
    return asyncio.create_task(run_command(url, token, {"servers": ["app-1"], "command": command}))


async def pending_row(timeout: float = 20) -> Approval:
    """The one pending approval, once there is one."""
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            rows = list((await session.scalars(select(Approval).where(Approval.state == "pending"))).all())
        if rows or time.monotonic() > deadline:
            [row] = rows
            return row
        await asyncio.sleep(0.1)


async def until(check, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not check() and time.monotonic() < deadline:
        await asyncio.sleep(0.1)


async def test_a_proposal_with_approvals_publishes_after_its_record(world, recorder):
    url, inventory, _ = world

    calling = start(url, inventory.admin_token, "echo hi")
    row = await pending_row()
    await until(lambda: recorder.seen)

    assert recorder.seen == [["pending"]]
    await approve(row.id, inventory.owner)
    await calling


async def test_a_fully_allowlisted_call_publishes_nothing_on_record(world, recorder):
    url, inventory, first = world
    await make_allowlist_entry(first.id, "uptime", inventory.owner)

    is_error, _ = await run_command(url, inventory.admin_token, {"servers": ["app-1"], "command": "uptime"})

    assert not is_error
    assert recorder.seen == []


async def test_a_run_publishes_after_its_finish(world, recorder):
    url, inventory, _ = world

    calling = start(url, inventory.admin_token, "echo hi")
    await approve((await pending_row()).id, inventory.owner)
    is_error, _ = await calling

    assert not is_error
    assert recorder.seen == [["pending"], ["run"]]


async def test_a_rejection_publishes_after_its_finish(world, recorder):
    url, inventory, _ = world

    calling = start(url, inventory.admin_token, "echo no")
    await decide((await pending_row()).id, "rejected", inventory.owner)
    await calling

    assert recorder.seen == [["pending"], ["rejected"]]


async def test_an_expiry_publishes_after_its_finish(world, recorder):
    url, inventory, _ = world

    calling = start(url, inventory.admin_token, "echo late")
    row = await pending_row()
    await as_role("UPDATE approvals SET expires_at = now() - interval '1 second' WHERE id = :id", {"id": row.id})
    await calling

    assert recorder.seen == [["pending"], ["rejected"]]


async def test_a_caller_that_goes_away_publishes_after_its_finish(world, recorder):
    url, inventory, _ = world
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "run_command", "arguments": {**ASKED, "servers": ["app-1"], "command": "echo gone"}},
    }
    client = httpx.AsyncClient(
        headers={
            "Authorization": f"Bearer {inventory.admin_token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
    )
    posting = asyncio.create_task(client.post(url + "/mcp", json=body, timeout=60))
    await pending_row()
    posting.cancel()
    await client.aclose()

    await until(lambda: len(recorder.seen) == 2)

    assert recorder.seen == [["pending"], ["failed"]]


async def test_end_interrupted_publishes_once_when_it_ended_some(clean_auth, gateway_sessions, recorder):
    person = await make_user("asker@example.com")
    await make_tool_call(person)
    await make_tool_call(person)

    assert await end_interrupted(gateway_sessions) == 2
    assert recorder.seen == [["failed", "failed"]]

    assert await end_interrupted(gateway_sessions) == 0
    assert len(recorder.seen) == 1


async def test_a_gateway_without_valkey_works(world, monkeypatch):
    url, inventory, _ = world
    monkeypatch.setattr(
        "app.core.valkey.get_settings", lambda: get_settings().model_copy(update={"valkey_url": None})
    )

    calling = start(url, inventory.admin_token, "echo hi")
    await approve((await pending_row()).id, inventory.owner)
    is_error, answer = await calling

    assert not is_error
    assert answer["outcome"] == "run"
