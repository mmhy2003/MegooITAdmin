"""Shared helpers of the process action tests: real processes on the fake server, their start time and state, the
action routes, a person acting on a pinned server, and the fake server's own container id."""

import re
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


def freed(fake_server, pid: int) -> bool:
    """Waits up to 5 s until no process holds this PID, not even a zombie."""
    deadline = time.monotonic() + 5
    while fake_server.exec("test", "-e", f"/proc/{pid}").returncode == 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    return fake_server.exec("test", "-e", f"/proc/{pid}").returncode != 0


def start_with_pid(fake_server, pid: int, *command: str) -> None:
    """Starts the command as root with exactly this PID (tools/fake-server/start-with-pid)."""
    started = fake_server.exec("start-with-pid", str(pid), *command)
    assert started.returncode == 0, started.stderr
    assert int(started.stdout.strip()) == pid


def replaced(fake_server) -> tuple[int, int, int]:
    """A real replacement (PRD 16.1): process A (`sleep`) starts and ends, then B (`perl`, sleeping) gets its PID.
    Returns the PID, A's start time and B's. The caller kills B."""
    pid = start_process(fake_server)
    start_a = start_of(fake_server, pid)
    kill(fake_server, pid)
    assert freed(fake_server, pid), f"PID {pid} is still taken"
    start_with_pid(fake_server, pid, "perl", "-e", "sleep 300")
    return pid, start_a, start_of(fake_server, pid)


def platform_session(fake_server) -> tuple[int, list[int]]:
    """A platform session's live container log: a shell of megoo's runs `sudo -n megoo-ctl docker logs web --follow`
    and waits for it. Returns the shell's PID and the PIDs of the root processes under it (sudo, and the docker stub's
    tail -F), once tail runs. The stub follows only while its fixture exists, and tail outlives the fixture."""
    with fake_server.fixture("docker_logs", ""):
        shell = start_process(fake_server, "sh -c 'sudo -n /usr/local/sbin/megoo-ctl docker logs web --follow; :'",
                              user="megoo")
        return shell, _root_below(fake_server, shell)


def _root_below(fake_server, shell: int) -> list[int]:
    """The PIDs of the processes under the shell, all root, once the docker stub's tail runs among them."""
    deadline = time.monotonic() + 5
    while True:
        table = fake_server.exec("ps", "-e", "-o", "pid=,ppid=,user:32=,comm=").stdout.split("\n")
        procs = [line.split() for line in table if line.strip()]
        below, todo = [], [shell]
        while todo:
            parent = todo.pop()
            children = [p for p in procs if int(p[1]) == parent]
            below += children
            todo += [int(p[0]) for p in children]
        if any(p[3] == "tail" for p in below):
            assert {p[2] for p in below} == {"root"}, below
            return [int(p[0]) for p in below]
        assert time.monotonic() < deadline, f"no tail under {shell}: {below}"
        time.sleep(0.1)


def end_session(fake_server, shell: int, root: list[int]) -> None:
    for pid in [*root, shell]:
        kill(fake_server, pid)


@asynccontextmanager
async def acting(fake_server, name: str, api, clock, *, email: str = ADA, role: str = "admin"):
    """A pinned server of its own group, a person with `role` in that group, and their browser."""
    server = await pinned_server(fake_server, name)
    async with signed_in(api, clock, email) as (person, http):
        await add_grant(person.id, server.server_group_id, role)
        yield server, person, http


def own_container_id(fake_server) -> str:
    """The fake server's own container id, as its PID 1's cgroup path names it ("docker-<id>.scope")."""
    result = fake_server.exec("cat", "/proc/1/cgroup")
    assert result.returncode == 0, result.stderr
    match = re.search(r"docker-([0-9a-f]{64})\.scope", result.stdout)
    assert match, result.stdout
    return match[1]
