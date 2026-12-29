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
from executor_helpers import bearer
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
KB_ENTRY = "5b0f3c1e-7d2a-4c55-9a51-0d6f5a1c2b3d"
PLATFORM_READS: dict[str, dict] = {
    "list_servers": {},
    "get_server": {"server": "probe-1"},
    "query_metrics": {"server": "probe-1", "metrics": ["cpu.used_percent"], "last": "1h"},
    "list_secrets": {},
    "kb_search": {"query": "probe"},
    "kb_read": {"entry_id": KB_ENTRY},
    "kb_write": {"type": "resolution", "title": "Probe", "body": "Fixed.", "servers": ["probe-1"]},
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


async def approvals() -> list[Approval]:
    async with owner_session() as session:
        return list((await session.scalars(select(Approval).order_by(Approval.step, Approval.created_at))).all())


async def two_approvers(world: World) -> None:
    await as_role(
        "UPDATE server_groups SET destructive_approval = 'two_approvers' WHERE id = :id", {"id": world.group_id}
    )


async def ask_door(executor_door, row: Approval) -> tuple[int, dict]:
    """Asks the executor's door to run the row's command on its basis, as the gateway would."""
    response = await executor_door.post(
        "/internal/executions",
        json={
            "server_id": str(row.server_id),
            "command": row.command,
            "secrets": [],
            "tool_call_id": str(row.tool_call_id),
            "approval_id": str(row.id),
        },
        headers=bearer(),
    )
    return response.status_code, response.json()


APPROVAL_PENDING = (409, {"detail": {"reason": "not_approved", "why": "approval_pending"}})


async def rejected(world: World, row: Approval, calling_: asyncio.Task) -> None:
    """The Admin rejects the proposal, and the waiting call answers rejected."""
    response = await world.admin_client.post(f"/api/proposals/{row.tool_call_id}/reject", json={"reason": "Not now"})
    assert response.status_code == 200, response.text
    is_error, answer = await calling_
    assert (is_error, answer["outcome"]) == (True, "rejected")


async def test_a_proposal_on_two_servers_with_one_row_approved_runs_on_neither(world: World, fake_server):
    before = fake_server.sign_ins()

    calling_ = start(world, "run_command", {**CASES["run_command"], "servers": ["probe-1", "probe-2"]})
    first, second = await pending_rows(2)
    await approve(first.id, world.admin)
    await asyncio.sleep(1.5)
    await nothing_ran(fake_server, before)
    await decide(second.id, "rejected", world.admin)
    is_error, answer = await calling_

    assert (is_error, answer["outcome"]) == (True, "rejected")
    await nothing_ran(fake_server, before)


async def test_a_destructive_proposal_with_one_of_two_approvals_runs_nothing(world: World, fake_server, executor_door):
    await two_approvers(world)
    before = fake_server.sign_ins()

    calling_ = start(world, "run_command", {**CASES["run_command"], "command": "rm -r /tmp/megoo-bypass-probe"})
    [row] = await pending_rows(1)
    approving = await world.admin_client.post(f"/api/proposals/{row.tool_call_id}/approve", json={"code": None})
    [after] = await approvals()
    await asyncio.sleep(1.5)

    assert row.risk_class == "destructive"
    assert approving.status_code == 200, approving.text
    assert (after.state, after.approver_id) == ("pending", world.admin)
    await nothing_ran(fake_server, before)
    assert await ask_door(executor_door, after) == APPROVAL_PENDING
    await nothing_ran(fake_server, before)
    await rejected(world, row, calling_)
    await nothing_ran(fake_server, before)


async def test_an_edited_command_leaves_nothing_to_run_on_the_old_approval(world: World, fake_server, executor_door):
    await two_approvers(world)
    before = fake_server.sign_ins()
    arguments = {**ASKED, "servers": ["probe-1"], "steps": ["rm -r /tmp/megoo-bypass-probe", "echo two"]}

    calling_ = start(world, "run_command", arguments)
    old, _ = await pending_rows(2)
    approving = await world.admin_client.post(f"/api/proposals/{old.tool_call_id}/approve", json={"code": None})
    edited = await world.owner_client.post(
        f"/api/proposals/{old.tool_call_id}/steps/1/command", json={"command": "echo one"}
    )
    rows = {(row.step, row.command): row for row in await approvals()}

    assert approving.status_code == 200, approving.text
    assert edited.status_code == 200, edited.text
    assert rows[(1, "rm -r /tmp/megoo-bypass-probe")].state == "replaced"
    assert rows[(1, "echo one")].replaces_id == old.id
    assert rows[(2, "echo two")].approver_id is None
    assert await ask_door(executor_door, rows[(1, "rm -r /tmp/megoo-bypass-probe")]) == APPROVAL_PENDING
    await nothing_ran(fake_server, before)
    await rejected(world, old, calling_)
    await nothing_ran(fake_server, before)


async def test_people_who_may_not_approve_get_403_and_nothing_runs(world: World, fake_server):
    before = fake_server.sign_ins()

    calling_ = start(world, "run_command", CASES["run_command"])
    [row] = await pending_rows(1)
    answers = [
        (await client.post(f"/api/proposals/{row.tool_call_id}/approve", json={"code": None})).status_code
        for client in (world.operator_client, world.auditor_client, world.asker_client)
    ]

    assert answers == [403, 403, 403]
    assert [(row.state, row.approver_id) for row in await approvals()] == [("pending", None)]
    await nothing_ran(fake_server, before)
    await rejected(world, row, calling_)
    await nothing_ran(fake_server, before)


async def test_a_forbidden_command_is_blocked_and_asks_nothing(world: World, fake_server):
    before = fake_server.sign_ins()

    is_error, answer = await calling(world, "run_command", {**CASES["run_command"], "command": "rm -rf /"})

    assert (is_error, answer["outcome"], answer["reason"]) == (True, "blocked", "forbidden")
    assert (await the_call()).state == "blocked"
    assert await approvals() == []
    await nothing_ran(fake_server, before)


async def test_the_platform_reads_answer_with_no_sign_in_approval_or_execution(world: World, fake_server):
    await as_role(
        "INSERT INTO kb_entries (id, type, title, current_version, state)"
        " VALUES (:id, 'runbook', 'Probe', 1, 'unreviewed')",
        {"id": KB_ENTRY},
    )
    await as_role(
        "INSERT INTO kb_versions (entry_id, number, title, body, tags, servers, author_type, author_name)"
        " VALUES (:id, 1, 'Probe', 'The probe.', '{}', '[]', 'human', 'Ana')",
        {"id": KB_ENTRY},
    )
    before = fake_server.sign_ins()

    for tool, arguments in PLATFORM_READS.items():
        is_error, answer = await calling(world, tool, arguments)
        assert not is_error, (tool, answer)

    assert await approvals() == []
    await nothing_ran(fake_server, before)
    assert set(PLATFORM_READS) == {
        name for name, spec in TOOLS.items() if spec.risk_class == RiskClass.PLATFORM_READ
    }
