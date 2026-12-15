"""The approval-bypass suite at the gateway's tools (PRD §8, §13): the layer an agent uses. Each tool that reaches a
server is called over MCP with a session token, as the agent worker calls it, and is left waiting, rejected, expired,
approved only after its caller left, or edited. Nothing runs each time: no execution row, and no new sign-in on the
fake server."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from uuid import UUID

import httpx
import pytest
from approvals_helpers import approve, as_role, decide
from auth_helpers import add_grant, make_group, signed_in
from conftest import owner_session
from gateway_helpers import TEST_KEY, call, fake_server_in, gateway_with_executor, make_agent_session, mcp_client
from httpx import AsyncClient
from sqlalchemy import func, select

from app.agents.models import PROPOSAL_TOOLS, ToolCall
from app.approvals.models import Approval, Execution
from app.audit.events import RiskClass
from app.gateway import tokens
from app.gateway.tools import TOOLS

WHY = {"reason": "Probe the approval rule"}
ASKED = {**WHY, "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
CASES: dict[str, dict] = {
    "run_command": {**ASKED, "servers": ["probe-1"], "command": "echo probe"},
    "read_file": {**WHY, "server": "probe-1", "path": "/etc/hostname"},
    "write_file": {**ASKED, "server": "probe-1", "path": "/tmp/megoo-bypass-probe", "content": "probe\n"},
    "read_logs": {**WHY, "server": "probe-1", "source": {"kind": "journal"}},
    "list_processes": {**WHY, "server": "probe-1"},
}
PLATFORM_READS: dict[str, dict] = {
    "list_servers": {},
    "get_server": {"server": "probe-1"},
    "query_metrics": {"server": "probe-1", "metrics": ["cpu.used_percent"]},
    "list_secrets": {},
}


@dataclass(frozen=True)
class World:
    url: str
    token: str  # the asker's agent session: an Operator of the group
    group_id: UUID
    admin: UUID
    admin_client: AsyncClient
    owner_client: AsyncClient
    operator_client: AsyncClient  # another Operator of the group
    auditor_client: AsyncClient
    asker_client: AsyncClient


@pytest.fixture
async def world(api, clock, gateway_sessions, executor_sessions, executor, fake_server) -> AsyncIterator[World]:
    group = await make_group("probe")
    await fake_server_in(fake_server, group.id, "probe-1")
    await fake_server_in(fake_server, group.id, "probe-2")
    async with AsyncExitStack() as stack:
        asker, asker_client = await stack.enter_async_context(signed_in(api, clock, "asker@example.com"))
        admin, admin_client = await stack.enter_async_context(signed_in(api, clock, "admin@example.com"))
        _, owner_client = await stack.enter_async_context(signed_in(api, clock, "owner@example.com", "owner"))
        operator, operator_client = await stack.enter_async_context(signed_in(api, clock, "operator@example.com"))
        _, auditor_client = await stack.enter_async_context(signed_in(api, clock, "auditor@example.com", "auditor"))
        await add_grant(asker.id, group.id, "operator")
        await add_grant(admin.id, group.id, "admin")
        await add_grant(operator.id, group.id, "operator")
        token = tokens.make(TEST_KEY, await make_agent_session(asker.id))
        url = await stack.enter_async_context(gateway_with_executor(gateway_sessions, executor_sessions))
        yield World(
            url=url,
            token=token,
            group_id=group.id,
            admin=admin.id,
            admin_client=admin_client,
            owner_client=owner_client,
            operator_client=operator_client,
            auditor_client=auditor_client,
            asker_client=asker_client,
        )


async def calling(world: World, tool: str, arguments: dict) -> tuple[bool, dict]:
    async with mcp_client(world.url, world.token) as session:
        return await call(session, tool, arguments)


def start(world: World, tool: str, arguments: dict) -> asyncio.Task:
    return asyncio.create_task(calling(world, tool, arguments))


async def pending_rows(count: int, timeout: float = 20) -> list[Approval]:
    """The pending approvals, by step and server, once there are `count` of them."""
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            query = select(Approval).where(Approval.state == "pending").order_by(Approval.step, Approval.server_name)
            rows = list((await session.scalars(query)).all())
        if len(rows) >= count or time.monotonic() > deadline:
            assert len(rows) == count, rows
            return rows
        await asyncio.sleep(0.1)


async def the_call() -> ToolCall:
    async with owner_session() as session:
        [row] = (await session.scalars(select(ToolCall))).all()
        return row


async def executions() -> int:
    async with owner_session() as session:
        return await session.scalar(select(func.count()).select_from(Execution))


async def nothing_ran(fake_server, before: int) -> None:
    """No execution row, and no sign-in on the fake server since `before` was counted."""
    assert await executions() == 0
    assert fake_server.sign_ins() == before


async def left(world: World, tool: str) -> tuple[ToolCall, Approval]:
    """Calls the tool over a raw MCP post and goes away once its approval row exists; the call, once it has ended, and
    the row."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": CASES[tool]}}
    client = httpx.AsyncClient(
        headers={
            "Authorization": f"Bearer {world.token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
    )
    posting = asyncio.create_task(client.post(world.url + "/mcp", json=body, timeout=60))
    [row] = await pending_rows(1)
    posting.cancel()
    await client.aclose()
    deadline = time.monotonic() + 10
    while (called := await the_call()).state == "pending" and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    return called, row


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_a_waiting_proposal_runs_nothing(world: World, fake_server, tool: str):
    before = fake_server.sign_ins()

    calling_ = start(world, tool, CASES[tool])
    [row] = await pending_rows(1)
    await asyncio.sleep(1.5)
    await nothing_ran(fake_server, before)
    await decide(row.id, "rejected", world.admin)
    is_error, answer = await calling_

    assert is_error
    assert answer["outcome"] == "rejected"
    await nothing_ran(fake_server, before)


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_a_rejected_proposal_runs_nothing(world: World, fake_server, tool: str):
    before = fake_server.sign_ins()

    calling_ = start(world, tool, CASES[tool])
    [row] = await pending_rows(1)
    rejected = await world.admin_client.post(f"/api/proposals/{row.tool_call_id}/reject", json={"reason": "Not now"})
    is_error, answer = await calling_

    assert rejected.status_code == 200, rejected.text
    assert is_error
    assert answer["outcome"] == "rejected"
    assert (await the_call()).state == "rejected"
    await nothing_ran(fake_server, before)


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_an_expired_proposal_runs_nothing(world: World, fake_server, tool: str):
    before = fake_server.sign_ins()

    calling_ = start(world, tool, CASES[tool])
    [row] = await pending_rows(1)
    await as_role("UPDATE approvals SET expires_at = now() - interval '1 second' WHERE id = :id", {"id": row.id})
    is_error, answer = await calling_

    assert is_error
    assert answer == {"outcome": "rejected", "reason": "expired", "by": None}
    await nothing_ran(fake_server, before)


@pytest.mark.parametrize("tool", sorted(CASES))
async def test_a_proposal_approved_after_its_caller_left_runs_nothing(world: World, fake_server, tool: str):
    before = fake_server.sign_ins()

    called, row = await left(world, tool)
    approving = await world.admin_client.post(f"/api/proposals/{row.tool_call_id}/approve", json={"code": None})
    await approve(row.id, world.admin)
    await asyncio.sleep(1.5)

    assert (called.state, called.detail) == ("failed", "caller_gone")
    assert (approving.status_code, approving.json()) == (409, {"detail": "withdrawn"})
    await nothing_ran(fake_server, before)


@pytest.mark.parametrize("tool", sorted(CASES.keys() - {"run_command"}))
async def test_a_tool_that_cannot_be_edited_answers_not_editable(world: World, fake_server, tool: str):
    before = fake_server.sign_ins()

    calling_ = start(world, tool, CASES[tool])
    [row] = await pending_rows(1)
    edited = await world.owner_client.post(
        f"/api/proposals/{row.tool_call_id}/steps/1/command", json={"command": "echo edited"}
    )

    assert (edited.status_code, edited.json()) == (409, {"detail": "not_editable"})
    await nothing_ran(fake_server, before)
    await decide(row.id, "rejected", world.admin)
    is_error, answer = await calling_
    assert (is_error, answer["outcome"]) == (True, "rejected")
    await nothing_ran(fake_server, before)


def test_the_cases_cover_every_tool_that_reaches_a_server():
    assert set(CASES) == PROPOSAL_TOOLS
    for name, spec in TOOLS.items():
        assert name in PROPOSAL_TOOLS or spec.risk_class == RiskClass.PLATFORM_READ, name
