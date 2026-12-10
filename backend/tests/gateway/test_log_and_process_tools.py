"""read_logs and list_processes end to end, within the person's switches: a real MCP client calls the gateway, the
owner approves by writing the approvals as the API would, and the executor's door runs the one built command on the
fake server. And get_server says which account commands run as."""

import asyncio
import time

import pytest
from approvals_helpers import approve, decide, make_allowlist_entry
from conftest import owner_session
from gateway_helpers import call, fake_server_in, gateway_with_executor, make_inventory, mcp_client
from sqlalchemy import func, select, update

from app.approvals.models import Approval
from app.access.models import RoleGrant
from app.gateway.executor_door import ExecutorDoor
from app.gateway.tools.commands import MAX_OUTPUT_LIMIT_KB
from app.gateway.tools.processes import PS_COMMAND, processes_of
from app.inventory.models import Server
from app.logs.models import LogFileAllowlist

WHY = {"reason": "See why the app restarts"}
JOURNAL = "2026-12-10T10:00:00+0000 app-1 app[1]: started\n2026-12-10T10:00:01+0000 app-1 app[1]: ready\n"


@pytest.fixture
async def world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    server = await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory, fake_server, server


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


async def approvals() -> int:
    async with owner_session() as session:
        return await session.scalar(select(func.count()).select_from(Approval))


async def switch_off(user_id, group_id, name: str) -> None:
    async with owner_session() as session:
        await session.execute(
            update(RoleGrant)
            .where(RoleGrant.user_id == user_id, RoleGrant.server_group_id == group_id)
            .values({name: False})
        )
        await session.commit()


async def allow_log_file(group_id, pattern: str) -> None:
    async with owner_session() as session:
        session.add(LogFileAllowlist(server_group_id=group_id, pattern=pattern))
        await session.commit()


async def test_an_operator_without_view_logs_is_blocked_and_nothing_waits(world):
    url, inventory, _, _ = world
    await switch_off(inventory.operator, inventory.staging.server_group_id, "view_logs")

    is_error, answer = await calling(
        url, inventory.operator_token, "read_logs", {**WHY, "server": "app-1", "source": {"kind": "journal"}}
    )

    assert is_error
    assert answer == {"outcome": "blocked", "reason": "not_allowed", "server": "app-1"}
    assert await approvals() == 0


async def test_a_log_file_outside_the_groups_allowlist_is_blocked(world):
    url, inventory, _, _ = world
    await allow_log_file(inventory.staging.server_group_id, "/var/log/nginx/*.log")

    source = {"kind": "file", "path": "/var/log/auth.log"}
    arguments = {**WHY, "server": "app-1", "source": source}
    is_error, answer = await calling(url, inventory.admin_token, "read_logs", arguments)

    assert (is_error, answer["outcome"], answer["reason"]) == (True, "blocked", "not_allowed")
    assert await approvals() == 0


async def test_a_log_file_in_the_allowlist_holds_the_tail_command(world):
    url, inventory, _, _ = world
    await allow_log_file(inventory.staging.server_group_id, "/var/log/nginx/*.log")

    source = {"kind": "file", "path": "/var/log/nginx/error.log"}
    task = start(url, inventory.admin_token, "read_logs", {**WHY, "server": "app-1", "source": source, "lines": 50})
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    await task

    assert (row.command, row.risk_class) == ("tail -n 50 -- /var/log/nginx/error.log", "server_read")


async def test_a_container_source_holds_the_megoo_ctl_command(world):
    url, inventory, _, _ = world

    source = {"kind": "container", "name": "web"}
    task = start(url, inventory.admin_token, "read_logs", {**WHY, "server": "app-1", "source": source})
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    await task

    assert row.command == "sudo -n /usr/local/sbin/megoo-ctl docker logs web --tail 200"
    assert row.risk_class == "server_read"


async def test_a_journal_read_approved_answers_its_lines(world):
    url, inventory, fake_server, _ = world
    source = {"kind": "journal", "unit": "app.service"}

    with fake_server.fixture("journalctl", JOURNAL):
        fake_server.clear_tool_log()
        task = start(url, inventory.admin_token, "read_logs", {**WHY, "server": "app-1", "source": source})
        row = await pending()
        await approve(row.id, inventory.owner)
        is_error, answer = await task

    assert row.command == "journalctl --no-pager -o short-iso -n 200 -u app.service"
    assert (row.kind, row.risk_class) == ("command", "server_read")
    assert not is_error
    assert answer == {
        "outcome": "run",
        "server": "app-1",
        "source": {"kind": "journal", "unit": "app.service"},
        "lines": JOURNAL.splitlines(),
        "truncated": False,
    }
    assert fake_server.tool_log() == ["journalctl [--no-pager] [-o] [short-iso] [-n] [200] [-u] [app.service]"]


async def test_lines_sets_the_count_asked_of_the_server(world):
    url, inventory, _, _ = world

    arguments = {**WHY, "server": "app-1", "source": {"kind": "journal"}, "lines": 1000}
    task = start(url, inventory.admin_token, "read_logs", arguments)
    row = await pending()
    await decide(row.id, "rejected", inventory.owner)
    await task

    assert row.command == "journalctl --no-pager -o short-iso -n 1000"


@pytest.mark.parametrize(
    "arguments",
    [
        {"source": {"kind": "journal"}, "lines": 0},
        {"source": {"kind": "journal"}, "lines": 1001},
        {"source": {"kind": "journal", "unit": "-x"}},
        {"source": {"kind": "file", "path": "/var/log/../shadow"}},
        {"source": {"kind": "container", "name": "a b"}},
        {"source": {"kind": "socket"}},
        {"source": {"kind": "journal"}, "reason": ""},
    ],
)
async def test_read_logs_refuses_invalid_arguments(world, arguments):
    url, inventory, _, _ = world

    is_error, answer = await calling(url, inventory.admin_token, "read_logs", {**WHY, "server": "app-1", **arguments})

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


async def test_list_processes_approved_answers_rows_sorted_and_cut(world):
    url, inventory, _, _ = world

    arguments = {**WHY, "server": "app-1", "sort": "memory", "limit": 3}
    task = start(url, inventory.operator_token, "list_processes", arguments)
    row = await pending()
    await approve(row.id, inventory.owner)
    is_error, answer = await task

    assert (row.command, row.risk_class) == (PS_COMMAND, "server_read")
    assert not is_error
    assert (answer["outcome"], answer["server"], answer["truncated"]) == ("run", "app-1", True)
    processes = answer["processes"]
    assert len(processes) == 3
    keys = {"pid", "user", "cpu", "memory", "command", "unit", "container"}
    assert all(set(process) == keys for process in processes)
    assert [process["memory"] for process in processes] == sorted((p["memory"] for p in processes), reverse=True)


async def test_list_processes_without_view_processes_is_blocked(world):
    url, inventory, _, _ = world
    await switch_off(inventory.operator, inventory.staging.server_group_id, "view_processes")

    is_error, answer = await calling(url, inventory.operator_token, "list_processes", {**WHY, "server": "app-1"})

    assert is_error
    assert answer == {"outcome": "blocked", "reason": "not_allowed", "server": "app-1"}
    assert await approvals() == 0


async def test_list_processes_asks_one_command_whatever_the_sort_and_limit(world):
    url, inventory, _, _ = world
    commands = []

    for arguments in ({"sort": "cpu", "limit": 5}, {"sort": "memory", "limit": 200}):
        task = start(url, inventory.admin_token, "list_processes", {**WHY, "server": "app-1", **arguments})
        row = await pending()
        await decide(row.id, "rejected", inventory.owner)
        await task
        commands.append(row.command)

    assert commands == [PS_COMMAND, PS_COMMAND]


async def test_one_allowlist_entry_runs_every_list_processes_without_approval(world):
    url, inventory, _, server = world
    await make_allowlist_entry(server.id, PS_COMMAND, inventory.owner)

    answers = [
        await calling(url, inventory.admin_token, "list_processes", {**WHY, "server": "app-1", **arguments})
        for arguments in ({"sort": "cpu", "limit": 1}, {"sort": "memory", "limit": 2})
    ]

    assert [(is_error, answer["outcome"], len(answer["processes"])) for is_error, answer in answers] == [
        (False, "run", 1),
        (False, "run", 2),
    ]
    assert await approvals() == 0


async def test_read_logs_and_list_processes_ask_the_executor_for_at_most_the_tools_output_limit(world, monkeypatch):
    url, inventory, _, server = world
    asked = []
    execute = ExecutorDoor.execute

    async def spy(self, body, timeout_seconds):
        asked.append(body["max_output_bytes"])
        return await execute(self, body, timeout_seconds)

    monkeypatch.setattr(ExecutorDoor, "execute", spy)
    await make_allowlist_entry(server.id, PS_COMMAND, inventory.owner)
    await calling(url, inventory.admin_token, "list_processes", {**WHY, "server": "app-1"})
    task = start(url, inventory.admin_token, "read_logs", {**WHY, "server": "app-1", "source": {"kind": "journal"}})
    await approve((await pending()).id, inventory.owner)
    await task

    assert asked == [MAX_OUTPUT_LIMIT_KB * 1024, MAX_OUTPUT_LIMIT_KB * 1024]


def test_processes_of_sorts_cuts_and_labels_the_rows():
    output = (
        "    1     0 root           0.1  0.5 9000 /init.scope /sbin/init\n"
        "  420     1 www-data      12.5  3.0  300 /system.slice/nginx.service nginx: worker process\n"
        "  777     1 root          40.0  1.0   20 /system.slice/docker-"
        + "a" * 64
        + ".scope python app.py --port 80\n"
    )

    processes, truncated = processes_of(output, "cpu", 2)

    assert truncated
    assert processes == [
        {"pid": 777, "user": "root", "cpu": 40.0, "memory": 1.0, "command": "python app.py --port 80", "unit": None,
         "container": "a" * 12},
        {"pid": 420, "user": "www-data", "cpu": 12.5, "memory": 3.0, "command": "nginx: worker process",
         "unit": "nginx.service", "container": None},
    ]
    by_memory, truncated = processes_of(output, "memory", 50)
    assert ([process["pid"] for process in by_memory], truncated) == ([420, 777, 1], False)
    assert by_memory[2]["unit"] == "init.scope"


async def test_get_server_says_commands_run_as_megoo_by_default(world):
    url, inventory, _, _ = world

    is_error, answer = await calling(url, inventory.admin_token, "get_server", {"server": "app-1"})

    assert not is_error
    assert (answer["command_account"], answer["command_account_has_sudo"]) == (None, False)


async def test_get_server_says_the_command_account_and_its_sudo(world):
    url, inventory, _, server = world
    async with owner_session() as session:
        await session.execute(
            update(Server)
            .where(Server.id == server.id)
            .values(connection_settings={"username": "megoo", "command_account": "megoo-run"})
        )
        await session.commit()

    is_error, answer = await calling(url, inventory.admin_token, "get_server", {"server": "app-1"})

    assert not is_error
    assert (answer["command_account"], answer["command_account_has_sudo"]) == ("megoo-run", True)
