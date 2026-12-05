"""Shared helpers of the process action tests: real processes on the fake server, their start time and state, the
action routes, and a person acting on a pinned server."""

import time
from contextlib import asynccontextmanager

from auth_helpers import add_grant, signed_in
from collector_helpers import pinned_server

ADA = "ada@example.com"


def route(server_id, pid, what: str) -> str:
    return f"/api/servers/{server_id}/processes/{pid}/{what}"


def start_process(fake_server, command: str = "setsid sleep 300", *, user: str | None = None) -> int:
    """Starts a process that outlives the exec, as root unless a user is given, and returns its PID."""
    started = fake_server.exec("sh", "-c", f"{command} > /dev/null 2>&1 < /dev/null & echo $!", user=user)
    assert started.returncode == 0, started.stderr
    return int(started.stdout.strip())


def start_of(fake_server, pid: int) -> int:
    """Field 22 of /proc/<pid>/stat: the start time in clock ticks since boot."""
    result = fake_server.exec("awk", '{sub(/^.*\\) /,""); print $20}', f"/proc/{pid}/stat")
    assert result.returncode == 0, result.stderr
    return int(result.stdout.strip())


def ps(fake_server, pid: int, field: str) -> str:
    return fake_server.exec("ps", "-o", f"{field}=", "-p", str(pid)).stdout.strip()


def alive(fake_server, pid: int) -> bool:
    stat = ps(fake_server, pid, "stat")
    return stat != "" and not stat.startswith("Z")


def ended(fake_server, pid: int) -> bool:
    deadline = time.monotonic() + 5
    while alive(fake_server, pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not alive(fake_server, pid)


def kill(fake_server, pid: int) -> None:
    fake_server.exec("kill", "-KILL", str(pid))


@asynccontextmanager
async def acting(fake_server, name: str, api, clock, *, email: str = ADA, role: str = "admin"):
    """A pinned server of its own group, a person with `role` in that group, and their browser."""
    server = await pinned_server(fake_server, name)
    async with signed_in(api, clock, email) as (person, http):
        await add_grant(person.id, server.server_group_id, role)
        yield server, person, http
