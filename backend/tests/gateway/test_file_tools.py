"""read_file and write_file end to end: a real MCP client calls the gateway as an Admin of staging, the owner approves
by writing the approvals as the API would, and the executor's door reads or writes the file on the fake server. Nothing
is read from the server before the approval."""

import asyncio
import time
import uuid

import pytest
from approvals_helpers import approve, decide
from conftest import owner_session
from gateway_helpers import call, fake_server_in, gateway_with_executor, make_inventory, mcp_client
from sqlalchemy import select

from app.approvals.models import Approval
from app.executor import files
from app.executor.schemas import MAX_COMMAND
from app.gateway.executor_door import ExecutorDoor
from app.gateway.tools.commands import MAX_OUTPUT_LIMIT_KB

READ = {"reason": "See the config"}
WRITE = {"reason": "Fix the port", "expected_effect": "The app listens on 8080", "undo": "Put 80 back"}


@pytest.fixture
async def world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    home = fake_server.exec("getent", "passwd", "megoo").stdout.split(":")[5]
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory, fake_server, home


def a_file(fake_server, home: str, text: str | None = None) -> str:
    """A fresh path in megoo's home, holding `text` when given."""
    path = f"{home}/file-{uuid.uuid4().hex[:8]}.txt"
    if text is not None:
        written = fake_server.exec("sh", "-c", 'cat > "$1"', "sh", path, input=text, user="megoo")
        assert written.returncode == 0, written.stderr
    return path


def contents(fake_server, path: str) -> str:
    return fake_server.exec("cat", path).stdout


async def calling(url: str, token: str, tool: str, arguments: dict) -> tuple[bool, dict]:
    async with mcp_client(url, token) as session:
        return await call(session, tool, arguments)


def start(url: str, token: str, tool: str, arguments: dict) -> asyncio.Task:
    return asyncio.create_task(calling(url, token, tool, arguments))


async def pending(timeout: float = 20) -> Approval:
    """The one pending approval, once there is one."""
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            rows = list((await session.scalars(select(Approval).where(Approval.state == "pending"))).all())
        if rows or time.monotonic() > deadline:
            [row] = rows
            return row
        await asyncio.sleep(0.1)


async def approved(task: asyncio.Task, owner) -> tuple[Approval, bool, dict]:
    row = await pending()
    await approve(row.id, owner)
    is_error, answer = await task
    return row, is_error, answer


async def test_read_file_answers_the_content(world):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home, "listen 80\n")

    task = start(url, inventory.admin_token, "read_file", {**READ, "server": "app-1", "path": path})
    row, is_error, answer = await approved(task, inventory.owner)

    assert (row.kind, row.risk_class, row.flags) == ("command", "server_read", [])
    assert row.command == f"head -c {64 * 1024 + 1} -- {path}"
    assert not is_error
    assert answer == {"outcome": "run", "server": "app-1", "path": path, "content": "listen 80\n", "truncated": False}


async def test_read_file_as_root_reads_through_sudo(world):
    url, inventory, _, _ = world

    arguments = {**READ, "server": "app-1", "path": "/etc/hostname", "as_root": True}
    task = start(url, inventory.admin_token, "read_file", arguments)
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    await task

    assert row.command == f"sudo -n head -c {64 * 1024 + 1} -- /etc/hostname"


async def test_read_file_cuts_at_max_kb_and_says_truncated(world):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home, "a" * 1024 + "b" * 100)

    task = start(url, inventory.admin_token, "read_file", {**READ, "server": "app-1", "path": path, "max_kb": 1})
    _, is_error, answer = await approved(task, inventory.owner)

    assert not is_error
    assert (answer["content"], answer["truncated"]) == ("a" * 1024, True)


async def test_read_file_of_a_missing_file_answers_its_exit_status_and_output(world):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home)

    task = start(url, inventory.admin_token, "read_file", {**READ, "server": "app-1", "path": path})
    _, is_error, answer = await approved(task, inventory.owner)

    assert not is_error
    assert set(answer) == {"outcome", "server", "exit_status", "output", "truncated"}
    assert (answer["outcome"], answer["server"], answer["exit_status"]) == ("run", "app-1", 1)
    assert "No such file" in answer["output"]


async def test_read_file_of_a_secret_path_is_flagged_and_stays_a_server_read(world):
    url, inventory, _, _ = world

    task = start(url, inventory.admin_token, "read_file", {**READ, "server": "app-1", "path": "/srv/.env"})
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    is_error, answer = await task

    assert (row.risk_class, row.flags) == ("server_read", ["secret_path"])
    assert (is_error, answer["outcome"]) == (True, "rejected")


async def test_read_file_normalises_the_path_in_the_approval(world):
    url, inventory, _, home = world

    task = start(url, inventory.admin_token, "read_file", {**READ, "server": "app-1", "path": f"{home}/a/../b.txt"})
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    await task

    assert row.command == f"head -c {64 * 1024 + 1} -- {home}/b.txt"


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "etc/hostname"},
        {"path": "/etc/hostname", "max_kb": 0},
        {"path": "/etc/hostname", "max_kb": 1025},
        {"path": "/etc/hostname", "reason": ""},
    ],
)
async def test_read_file_refuses_invalid_arguments(world, arguments):
    url, inventory, _, _ = world

    is_error, answer = await calling(url, inventory.admin_token, "read_file", {**READ, "server": "app-1", **arguments})

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


async def test_write_file_with_edits_holds_the_canonical_text_and_answers_the_diff(world):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home, "host a\nlisten 80\n")
    edits = [{"old": "listen 80", "new": "listen 8080"}]

    task = start(url, inventory.admin_token, "write_file", {**WRITE, "server": "app-1", "path": path, "edits": edits})
    row, is_error, answer = await approved(task, inventory.owner)

    assert row.command == files.canonical(path, False, edits=[("listen 80", "listen 8080")])
    assert (row.kind, row.risk_class, row.secret_names, row.flags) == ("file_write", "change", [], [])
    assert not is_error
    assert contents(fake_server, path) == "host a\nlisten 8080\n"
    assert set(answer) == {"outcome", "server", "path", "diff", "truncated"}
    assert (answer["outcome"], answer["server"], answer["path"], answer["truncated"]) == ("run", "app-1", path, False)
    assert "-listen 80\n+listen 8080\n" in answer["diff"]


async def test_write_file_asks_the_executor_for_at_most_the_tools_output_limit(world, monkeypatch):
    url, inventory, fake_server, home = world
    asked = []
    execute = ExecutorDoor.execute

    async def spy(self, body, timeout_seconds):
        asked.append(body["max_output_bytes"])
        return await execute(self, body, timeout_seconds)

    monkeypatch.setattr(ExecutorDoor, "execute", spy)
    path = a_file(fake_server, home)

    task = start(url, inventory.admin_token, "write_file", {**WRITE, "server": "app-1", "path": path, "content": "x\n"})
    _, is_error, _ = await approved(task, inventory.owner)

    assert not is_error
    assert asked == [MAX_OUTPUT_LIMIT_KB * 1024]


async def test_write_file_with_content_makes_a_new_file(world):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home)

    arguments = {**WRITE, "server": "app-1", "path": path, "content": "new\n"}
    task = start(url, inventory.admin_token, "write_file", arguments)
    row, is_error, answer = await approved(task, inventory.owner)

    assert row.command == files.canonical(path, False, content="new\n")
    assert not is_error
    assert contents(fake_server, path) == "new\n"
    assert "+new\n" in answer["diff"]


async def test_write_file_of_an_edit_not_found_answers_the_error(world):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home, "listen 80\n")
    edits = [{"old": "listen 443", "new": "listen 8443"}]

    task = start(url, inventory.admin_token, "write_file", {**WRITE, "server": "app-1", "path": path, "edits": edits})
    _, is_error, answer = await approved(task, inventory.owner)

    assert not is_error
    assert answer == {"outcome": "run", "server": "app-1", "error": "edit_not_found"}
    assert contents(fake_server, path) == "listen 80\n"


async def test_write_file_of_a_secret_path_is_flagged(world):
    url, inventory, _, _ = world

    arguments = {**WRITE, "server": "app-1", "path": "/srv/.env", "content": "A=1\n"}
    task = start(url, inventory.admin_token, "write_file", arguments)
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    await task

    assert (row.risk_class, row.flags, row.secret_names) == ("change", ["secret_path"], [])


@pytest.mark.parametrize(
    "arguments",
    [
        {"edits": [{"old": "same", "new": "same"}]},
        {"edits": [{"old": "", "new": "x"}]},
        {"edits": []},
        {"edits": [{"old": f"o{n}", "new": "n"} for n in range(21)]},
        {"edits": [{"old": "a", "new": "b"}], "content": "both"},
        {},
        {"content": "x" * MAX_COMMAND},
        {"content": "x", "path": "relative.txt"},
        {"content": "x", "undo": ""},
    ],
)
async def test_write_file_refuses_invalid_arguments(world, arguments):
    url, inventory, _, _ = world

    is_error, answer = await calling(
        url, inventory.admin_token, "write_file", {**WRITE, "server": "app-1", "path": "/etc/app.conf", **arguments}
    )

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


@pytest.mark.parametrize("tool", ["read_file", "write_file"])
async def test_nothing_is_read_from_the_server_before_the_approval(world, tool):
    url, inventory, fake_server, home = world
    path = a_file(fake_server, home, "listen 80\n")
    arguments = {**READ, **WRITE, "server": "app-1", "path": path}
    if tool == "write_file":
        arguments["edits"] = [{"old": "80", "new": "8080"}]
    else:
        del arguments["expected_effect"], arguments["undo"]
    before = fake_server.sign_ins()

    task = start(url, inventory.admin_token, tool, arguments)
    row = await pending()
    signed_in = fake_server.sign_ins()
    await approve(row.id, inventory.owner)
    is_error, _ = await task

    assert signed_in == before
    assert not is_error
    assert fake_server.sign_ins() > before
