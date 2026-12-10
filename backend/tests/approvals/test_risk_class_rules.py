"""The task's "done when" end to end: a real MCP client calls the gateway as the agent of an Admin of staging, people
decide through the API (with their codes where the group's rule asks), and the executor runs on the fake server. Each
risk class follows its rule, and a command changed after its approval needs a new one."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import pyotp
import pytest
from approvals_helpers import as_role, make_approval, make_tool_call
from auth_helpers import add_grant, code_for, make_user, other_client, sign_in
from conftest import owner_session
from executor_helpers import bearer, stored_secret
from gateway_helpers import Inventory, call, fake_server_in, gateway_with_executor, make_inventory, mcp_client
from httpx import AsyncClient
from sqlalchemy import select

from app.agents.models import ToolCall
from app.approvals.models import Approval, Execution
from app.auth.models import User
from app.inventory.models import Server

ASKED = {"reason": "Tidy the box", "expected_effect": "The folder changes", "undo": "Make it again"}


@dataclass(frozen=True)
class Person:
    user: User
    secret: str
    client: AsyncClient


@asynccontextmanager
async def person(api, clock, email: str, platform_role: str | None = None) -> AsyncIterator[Person]:
    """A signed-in browser of a new enrolled account named after the email."""
    user, secret = await make_user(email=email, name=email.split("@")[0], platform_role=platform_role)
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=email)
        yield Person(user, secret, client)


@dataclass(frozen=True)
class World:
    url: str
    inventory: Inventory
    first: Server
    second: Server
    ada: Person
    abe: Person
    owner: Person
    home: str


@pytest.fixture
async def world(api, clock, gateway_sessions, executor_sessions, executor, fake_server) -> AsyncIterator[World]:
    """Two servers of staging on the fake server, two Admins of staging and the Owner signed in, and the gateway that
    reaches the executor's door. The agent's person is the inventory's Admin, none of the three."""
    inventory = await make_inventory()
    group = inventory.staging.server_group_id
    first = await fake_server_in(fake_server, group, "app-1")
    second = await fake_server_in(fake_server, group, "app-2")
    home = fake_server.exec("getent", "passwd", "megoo").stdout.split(":")[5]
    async with AsyncExitStack() as stack:
        ada = await stack.enter_async_context(person(api, clock, "ada@example.com"))
        abe = await stack.enter_async_context(person(api, clock, "abe@example.com"))
        owner = await stack.enter_async_context(person(api, clock, "olive@example.com", "owner"))
        for admin in (ada, abe):
            await add_grant(admin.user.id, group, "admin")
        url = await stack.enter_async_context(gateway_with_executor(gateway_sessions, executor_sessions))
        yield World(url, inventory, first, second, ada, abe, owner, home)


def propose(world: World, arguments: dict) -> asyncio.Task:
    """The agent's run_command call on app-1, waiting for its outcome."""

    async def calling() -> tuple[bool, dict]:
        async with mcp_client(world.url, world.inventory.admin_token) as session:
            return await call(session, "run_command", {**ASKED, "servers": ["app-1"], **arguments})

    return asyncio.create_task(calling())


async def waiting(timeout: float = 20) -> UUID:
    """The proposal waiting for a decision, once its approvals are in."""
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            calls = set((await session.scalars(select(Approval.tool_call_id).where(Approval.state == "pending"))).all())
        if calls or time.monotonic() > deadline:
            [tool_call_id] = calls
            return tool_call_id
        await asyncio.sleep(0.1)


async def approve(decider: Person, tool_call_id: UUID, code: str | None = None):
    return await decider.client.post(f"/api/proposals/{tool_call_id}/approve", json={"code": code})


async def set_destructive_rule(world: World, value: str) -> None:
    """Sets the group's destructive rule through the API, as the Owner."""
    response = await world.owner.client.put(
        f"/api/server-groups/{world.first.server_group_id}/approval-policy",
        json={"destructive_approval": value, "own_session_approvals": False},
    )
    assert response.status_code == 200, response.text


def wrong_code(secret: str, clock) -> str:
    """A 6-digit code that matches none of the steps the check accepts now."""
    accepted = {pyotp.TOTP(secret).at(clock.now + timedelta(seconds=d)) for d in (-30, 0, 30)}
    return next(c for c in (f"{n:06d}" for n in range(314159, 1_000_000)) if c not in accepted)


def scratch(world: World, fake_server) -> str:
    """A fresh folder in megoo's home, holding one file, for a destructive command the fake server survives."""
    path = f"{world.home}/scratch-{uuid.uuid4().hex[:8]}"
    made = fake_server.exec("sh", "-c", 'mkdir "$1" && echo x > "$1/file"', "sh", path, user="megoo")
    assert made.returncode == 0, made.stderr
    return path


def exists(fake_server, path: str) -> bool:
    return fake_server.exec("test", "-e", path).returncode == 0


async def rows() -> list[Approval]:
    async with owner_session() as session:
        return list((await session.scalars(select(Approval).order_by(Approval.step, Approval.created_at))).all())


async def executions() -> list[Execution]:
    async with owner_session() as session:
        return list((await session.scalars(select(Execution).order_by(Execution.started_at))).all())


async def outcome(task: asyncio.Task) -> tuple[bool, dict]:
    return await asyncio.wait_for(task, 60)


def ran(answer: dict) -> list[tuple[str, int]]:
    """Each step's (command, exit status) on its one server."""
    return [(step["command"], step["results"][0]["exit_status"]) for step in answer["steps"]]


async def test_a_server_read_runs_after_one_approval_and_with_an_allowlist_entry_with_none(world):
    task = propose(world, {"command": "uptime"})
    proposal = await waiting()
    [row] = await rows()
    assert row.risk_class == "server_read"

    approved = await approve(world.ada, proposal)
    is_error, answer = await outcome(task)

    assert approved.status_code == 200, approved.text
    assert (is_error, answer["outcome"], ran(answer)) == (False, "run", [("uptime", 0)])
    [execution] = await executions()
    assert execution.approval_id == row.id

    added = await world.ada.client.post(f"/api/servers/{world.first.id}/allowlist", json={"command": "uptime"})
    assert added.status_code == 201, added.text
    is_error, answer = await outcome(propose(world, {"command": "uptime"}))

    assert (is_error, answer["outcome"], ran(answer)) == (False, "run", [("uptime", 0)])
    assert [r.id for r in await rows()] == [row.id]
    [_, listed] = await executions()
    assert (listed.approval_id, str(listed.allowlist_id)) == (None, added.json()["id"])


async def test_a_change_runs_after_one_approval(world, fake_server):
    path = f"{world.home}/made-{uuid.uuid4().hex[:8]}"
    task = propose(world, {"command": f"mkdir -p {path}"})
    proposal = await waiting()

    approved = await approve(world.ada, proposal)
    is_error, answer = await outcome(task)

    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "approved"
    [row] = await rows()
    assert (row.risk_class, row.state, row.approver_id, row.second_approver_id) == (
        "change",
        "approved",
        world.ada.user.id,
        None,
    )
    assert (is_error, answer["outcome"], ran(answer)) == (False, "run", [(f"mkdir -p {path}", 0)])
    assert exists(fake_server, path)


async def test_destructive_under_one_with_code_runs_with_the_right_code_only(world, clock, fake_server):
    await set_destructive_rule(world, "one_with_code")
    path = scratch(world, fake_server)
    task = propose(world, {"command": f"rm -rf {path}"})
    proposal = await waiting()

    missing = await approve(world.ada, proposal)
    wrong = await approve(world.ada, proposal, wrong_code(world.ada.secret, clock))
    assert (missing.status_code, missing.json()) == (422, {"detail": "code_required"})
    assert (wrong.status_code, wrong.json()) == (401, {"detail": "wrong_code"})
    assert not task.done()
    assert exists(fake_server, path)

    right = await approve(world.ada, proposal, code_for(world.ada.secret, clock.now))
    is_error, answer = await outcome(task)

    assert right.status_code == 200, right.text
    [row] = await rows()
    assert (row.risk_class, row.state, row.second_approver_id) == ("destructive", "approved", None)
    assert row.second_factor_at is not None
    assert (is_error, answer["outcome"], ran(answer)) == (False, "run", [(f"rm -rf {path}", 0)])
    assert not exists(fake_server, path)


async def test_destructive_under_two_approvers_runs_after_two_people(world, fake_server):
    await set_destructive_rule(world, "two_approvers")
    path = scratch(world, fake_server)
    task = propose(world, {"command": f"rm -rf {path}"})
    proposal = await waiting()

    first = await approve(world.ada, proposal)
    again = await approve(world.ada, proposal)
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "waiting"
    assert (again.status_code, again.json()) == (409, {"detail": "second_approver_needed"})
    await asyncio.sleep(1.5)  # longer than the gateway's wait between two reads
    assert not task.done()
    assert await executions() == []

    second = await approve(world.abe, proposal)
    is_error, answer = await outcome(task)

    assert second.status_code == 200, second.text
    [row] = await rows()
    assert (row.state, row.approver_id, row.second_approver_id) == ("approved", world.ada.user.id, world.abe.user.id)
    assert row.second_factor_at is None
    assert (is_error, answer["outcome"], ran(answer)) == (False, "run", [(f"rm -rf {path}", 0)])
    assert not exists(fake_server, path)


async def test_destructive_under_two_approvers_with_codes_needs_a_code_from_each(world, clock, fake_server):
    await set_destructive_rule(world, "two_approvers_with_codes")
    path = scratch(world, fake_server)
    task = propose(world, {"command": f"rm -rf {path}"})
    proposal = await waiting()

    for decider in (world.ada, world.abe):
        missing = await approve(decider, proposal)
        assert (missing.status_code, missing.json()) == (422, {"detail": "code_required"})
        assert exists(fake_server, path)
        approved = await approve(decider, proposal, code_for(decider.secret, clock.now))
        assert approved.status_code == 200, approved.text
    is_error, answer = await outcome(task)

    [row] = await rows()
    assert (row.state, row.approver_id, row.second_approver_id) == ("approved", world.ada.user.id, world.abe.user.id)
    assert row.second_factor_at is not None
    assert (is_error, answer["outcome"], ran(answer)) == (False, "run", [(f"rm -rf {path}", 0)])
    assert not exists(fake_server, path)


async def test_a_forbidden_command_is_blocked_and_no_approval_row_exists(world):
    is_error, answer = await outcome(propose(world, {"command": "rm -rf /"}))

    assert is_error
    assert answer == {"outcome": "blocked", "reason": "forbidden", "rule": "rm_root", "server": None}
    async with owner_session() as session:
        [called] = (await session.scalars(select(ToolCall))).all()
    assert (called.state, called.risk_class) == ("blocked", "forbidden")
    assert await rows() == []
    assert await executions() == []


async def test_a_command_cannot_be_edited_once_approved(world):
    task = propose(world, {"steps": ["sleep 3", "echo two"]})
    proposal = await waiting()

    approved = await approve(world.ada, proposal)
    assert approved.status_code == 200, approved.text
    # The first step sleeps: the proposal is approved and still running.
    edited = await world.ada.client.post(f"/api/proposals/{proposal}/steps/2/command", json={"command": "echo three"})
    is_error, answer = await outcome(task)

    assert (edited.status_code, edited.json()) == (409, {"detail": "already_decided"})
    assert (is_error, ran(answer)) == (False, [("sleep 3", 0), ("echo two", 0)])
    assert [(r.step, r.command, r.state) for r in await rows()] == [
        (1, "sleep 3", "approved"),
        (2, "echo two", "approved"),
    ]
    assert [e.command for e in await executions()] == ["sleep 3", "echo two"]


COMMAND = 'echo "$DB_PASSWORD" ok'


@pytest.mark.parametrize(
    "changed",
    [
        {"command": 'echo "$DB_PASSWORD" oK'},
        {"server": "second"},
        {"secrets": ["DB_PASSWORD", "API_TOKEN"]},
    ],
    ids=["one-character", "another-server", "added-secret-name"],
)
async def test_an_execution_that_differs_from_its_approved_approval_is_refused(world, executor_door, changed):
    await stored_secret("DB_PASSWORD", b"db-value-1", server_id=world.first.id)
    await stored_secret("API_TOKEN", b"api-value-1", server_id=world.first.id)
    await as_role(
        "INSERT INTO secret_grants (id, secret_id, server_id)"
        " SELECT gen_random_uuid(), id, :server FROM secrets WHERE name = 'DB_PASSWORD'",
        {"server": world.second.id},
    )
    tool_call_id = await make_tool_call(world.inventory.admin)
    await make_approval(tool_call_id, world.first.id, COMMAND, ["DB_PASSWORD"], server_name="app-1")
    approved = await approve(world.ada, tool_call_id)
    assert approved.status_code == 200, approved.text
    [row] = await rows()
    exact = {
        "server_id": str(world.first.id),
        "command": COMMAND,
        "secrets": ["DB_PASSWORD"],
        "tool_call_id": str(tool_call_id),
        "approval_id": str(row.id),
    }
    body = {**exact, **{key: value for key, value in changed.items() if key != "server"}}
    if "server" in changed:
        body["server_id"] = str(world.second.id)

    refused = await executor_door.post("/internal/executions", json=body, headers=bearer())

    assert (refused.status_code, refused.json()) == (
        409,
        {"detail": {"reason": "not_approved", "why": "approval_mismatch"}},
    )
    assert await executions() == []
    exactly = await executor_door.post("/internal/executions", json=exact, headers=bearer(), timeout=60)
    assert exactly.status_code == 200, exactly.text
    assert exactly.json()["output"] == "[REDACTED:DB_PASSWORD] ok\n"
