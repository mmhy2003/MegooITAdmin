"""run_command end to end: a real MCP client calls the gateway as an Admin of staging, a person decides by writing the
approvals as the API would, and the executor's door runs the steps on the fake server. The call waits for the
decision, runs the steps in order, one server after the other, stops at the first failure, and answers the outcome."""

import asyncio
import time
from uuid import UUID

import httpx
import pytest
from approvals_helpers import approve, as_role, decide, make_allowlist_entry
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import call, fake_server_in, gateway_with_executor, make_inventory, mcp_client
from sqlalchemy import select
from vault_helpers import make_secret

from app.agents.models import ToolCall
from app.approvals.models import Approval, Execution

ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}


@pytest.fixture
async def world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    group = inventory.staging.server_group_id
    first = await fake_server_in(fake_server, group, "app-1")
    second = await fake_server_in(fake_server, group, "app-2")
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory, first, second


async def run_command(url: str, token: str, arguments: dict) -> tuple[bool, dict]:
    async with mcp_client(url, token) as session:
        return await call(session, "run_command", {**ASKED, **arguments})


def start(url: str, token: str, arguments: dict) -> asyncio.Task:
    return asyncio.create_task(run_command(url, token, arguments))


async def pending(count: int, timeout: float = 20) -> list[Approval]:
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


async def approve_all(count: int, approver: UUID) -> list[Approval]:
    rows = await pending(count)
    for row in rows:
        await approve(row.id, approver)
    return rows


async def tool_call() -> ToolCall:
    async with owner_session() as session:
        [row] = (await session.scalars(select(ToolCall))).all()
        return row


async def executions() -> list[Execution]:
    async with owner_session() as session:
        return list((await session.scalars(select(Execution).order_by(Execution.started_at))).all())


async def approvals() -> list[Approval]:
    async with owner_session() as session:
        return list((await session.scalars(select(Approval))).all())


def ran(server: str, output: str, results: dict) -> dict:
    return {
        "server": server,
        "exit_status": 0,
        "timed_out": False,
        "output": output,
        "truncated": False,
        "duration_ms": results["duration_ms"],
    }


async def test_an_approved_server_read_runs_and_answers_run(world):
    url, inventory, _, _ = world

    calling = start(url, inventory.admin_token, {"servers": ["app-1"], "command": "hostname"})
    [row] = await approve_all(1, inventory.owner)
    is_error, answer = await calling

    assert row.risk_class == "server_read"
    assert not is_error
    [step] = answer["steps"]
    [result] = step["results"]
    assert (step["step"], step["command"], step["edited_by"]) == (1, "hostname", None)
    assert (result["server"], result["exit_status"], result["timed_out"]) == ("app-1", 0, False)
    assert result["output"].strip()
    assert (answer["outcome"], answer["failed_at"]) == ("run", None)
    called = await tool_call()
    assert (called.state, called.detail, called.risk_class) == ("run", "completed", "server_read")
    assert called.finished_at is not None
    [execution] = await executions()
    assert (execution.approval_id, execution.tool_call_id, execution.command) == (row.id, called.id, "hostname")
    [event] = await events("tool_call.run")
    assert event.result_detail == {
        "tool": "run_command",
        "executions": [
            {
                "step": 1,
                "server_id": str(row.server_id),
                "execution_id": str(execution.id),
                "exit_status": 0,
                "error": None,
                "allowlisted": False,
            }
        ],
        "failed_at": None,
    }
    assert event.context["tool_call_id"] == str(called.id)


async def test_several_servers_and_a_plan_run_in_order(world):
    url, inventory, _, _ = world

    calling = start(url, inventory.admin_token, {"servers": ["app-2", "APP-1"], "steps": ["echo one", "echo two"]})
    await approve_all(4, inventory.owner)
    is_error, answer = await calling

    assert not is_error
    assert answer == {
        "outcome": "run",
        "steps": [
            {
                "step": number,
                "command": f"echo {word}",
                "edited_by": None,
                "results": [
                    ran(name, f"{word}\n", answer["steps"][number - 1]["results"][index])
                    for index, name in enumerate(["app-1", "app-2"])
                ],
            }
            for number, word in [(1, "one"), (2, "two")]
        ],
        "failed_at": None,
    }
    assert [(e.server_name, e.command) for e in await executions()] == [
        ("app-1", "echo one"),
        ("app-2", "echo one"),
        ("app-1", "echo two"),
        ("app-2", "echo two"),
    ]


async def test_the_plan_stops_at_the_first_failure_and_reports_the_rest_not_run(world):
    url, inventory, _, _ = world

    calling = start(url, inventory.admin_token, {"servers": ["app-1", "app-2"], "steps": ["false", "echo two"]})
    await approve_all(4, inventory.owner)
    is_error, answer = await calling

    assert not is_error
    [first, second] = answer["steps"]
    [failed, skipped] = first["results"]
    assert (failed["server"], failed["exit_status"]) == ("app-1", 1)
    assert skipped == {"server": "app-2", "not_run": True}
    assert second["results"] == [{"server": "app-1", "not_run": True}, {"server": "app-2", "not_run": True}]
    assert answer["failed_at"] == {"step": 1, "server": "app-1"}
    assert [e.command for e in await executions()] == ["false"]
    called = await tool_call()
    assert (called.state, called.detail) == ("run", "failed_at:1:app-1")
    [event] = await events("tool_call.run")
    assert event.result_detail["failed_at"] == {"step": 1, "server": "app-1"}
    assert [entry["exit_status"] for entry in event.result_detail["executions"]] == [1]


async def test_a_rejection_reaches_the_agent_with_its_reason_and_who(world):
    url, inventory, _, _ = world

    calling = start(url, inventory.admin_token, {"servers": ["app-1"], "command": "echo no"})
    [row] = await pending(1)
    await decide(row.id, "rejected", inventory.owner)
    is_error, answer = await calling

    assert is_error
    assert answer == {"outcome": "rejected", "reason": "Not now", "by": "owner@example.com"}
    called = await tool_call()
    assert (called.state, called.detail) == ("rejected", "rejected")
    [event] = await events("tool_call.rejected")
    assert event.result_detail == {"tool": "run_command", "reason": "rejected"}
    assert await executions() == []


async def test_an_expired_proposal_answers_rejected_expired(world):
    url, inventory, _, _ = world

    calling = start(url, inventory.admin_token, {"servers": ["app-1"], "command": "echo late"})
    [row] = await pending(1)
    await as_role("UPDATE approvals SET expires_at = now() - interval '1 second' WHERE id = :id", {"id": row.id})
    is_error, answer = await calling

    assert is_error
    assert answer == {"outcome": "rejected", "reason": "expired", "by": None}
    called = await tool_call()
    assert (called.state, called.detail) == ("rejected", "expired")
    [event] = await events("tool_call.rejected")
    assert event.result_detail == {"tool": "run_command", "reason": "expired"}


async def test_a_forbidden_command_is_blocked_with_its_rule_and_asks_nothing(world):
    url, inventory, _, _ = world

    arguments = {"servers": ["app-1"], "steps": ["uptime", "rm -rf /"]}

    is_error, answer = await run_command(url, inventory.admin_token, arguments)

    assert is_error
    assert answer == {"outcome": "blocked", "reason": "forbidden", "rule": "rm_root", "server": None}
    called = await tool_call()
    assert (called.state, called.detail, called.risk_class) == ("blocked", "forbidden", "forbidden")
    assert await approvals() == []
    assert await events("approval.requested") == []


async def test_a_secret_not_allowed_is_blocked(world):
    url, inventory, first, _ = world
    await make_secret("db_pass", first.server_group_id, env_var="DB_PASS")

    is_error, answer = await run_command(
        url, inventory.admin_token, {"servers": ["app-1"], "command": "echo hi", "secrets": ["db_pass"]}
    )

    assert is_error
    assert answer == {"outcome": "blocked", "reason": "secret_not_allowed", "secret": "db_pass", "server": "app-1"}
    assert (await tool_call()).state == "blocked"
    assert await approvals() == []


async def test_an_allowlisted_read_without_secrets_runs_without_approval(world):
    url, inventory, first, _ = world
    entry = await make_allowlist_entry(first.id, "uptime", inventory.owner)

    is_error, answer = await run_command(url, inventory.admin_token, {"servers": ["app-1"], "command": "uptime"})

    assert not is_error
    [step] = answer["steps"]
    [result] = step["results"]
    assert (result["server"], result["exit_status"]) == ("app-1", 0)
    assert await approvals() == []
    [execution] = await executions()
    assert (execution.allowlist_id, execution.approval_id) == (entry, None)
    assert (await tool_call()).state == "run"
    [event] = await events("tool_call.run")
    assert event.result_detail["executions"][0]["allowlisted"] is True
    assert await events("approval.requested") == []


async def test_a_caller_that_goes_away_while_waiting_ends_the_call_failed_caller_gone(world):
    url, inventory, _, _ = world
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
    [row] = await pending(1)
    posting.cancel()
    await client.aclose()

    deadline = time.monotonic() + 10
    while (called := await tool_call()).state == "pending" and time.monotonic() < deadline:
        await asyncio.sleep(0.1)

    assert (called.state, called.detail) == ("failed", "caller_gone")
    [event] = await events("tool_call.failed")
    assert event.result_detail == {"tool": "run_command", "reason": "caller_gone"}
    await approve(row.id, inventory.owner)
    await asyncio.sleep(1.5)
    assert await executions() == []


async def test_a_sixth_waiting_proposal_is_refused(world):
    url, inventory, _, _ = world
    for _ in range(5):
        await as_role(
            "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
            " VALUES (gen_random_uuid(), :session, 'run_command', '{}', 'change', 'pending')",
            {"session": inventory.admin_session},
        )

    is_error, answer = await run_command(url, inventory.admin_token, {"servers": ["app-1"], "command": "echo six"})

    assert (is_error, answer) == (True, {"error": "too_many_proposals"})
    assert await approvals() == []


async def test_an_edited_command_runs_with_who_edited_it(world):
    url, inventory, _, _ = world

    calling = start(url, inventory.admin_token, {"servers": ["app-1"], "command": "echo before"})
    [old] = await pending(1)
    edited = await as_role(
        "INSERT INTO approvals (id, tool_call_id, step, server_id, server_name, command, secret_names, risk_class,"
        " kind, request_hash, replaces_id, edited_by_id)"
        " SELECT gen_random_uuid(), tool_call_id, step, server_id, server_name, 'echo after', secret_names,"
        " risk_class, kind, '\\x'::bytea, id, :by FROM approvals WHERE id = :old RETURNING id",
        {"old": old.id, "by": inventory.owner},
    )
    await decide(old.id, "replaced", inventory.owner)
    await approve(edited, inventory.owner)
    is_error, answer = await calling

    assert not is_error
    [step] = answer["steps"]
    assert (step["command"], step["edited_by"]) == ("echo after", "owner@example.com")
    assert step["results"][0]["output"] == "after\n"
    [execution] = await executions()
    assert (execution.approval_id, execution.command) == (edited, "echo after")
