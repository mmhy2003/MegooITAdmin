"""containers.sh on the fake server: it lists Docker's containers through megoo-ctl, finds each running one's CPU time
and memory in any of the four documented cgroup places, and reads as denied or not available as the checks do."""

import itertools
import json
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from processes_helpers import own_container_id

from app.processes.listing import (
    CONTAINERS_SCRIPT,
    LIST_TIMEOUT,
    MAX_OUTPUT,
    ContainersListing,
    LiveContainer,
    read_containers,
)
from app.ssh import client
from app.ssh.client import ScriptResult

ID = "ab" * 32
_roots = itertools.count()


def docker_ps(container_id: str) -> str:
    """One running container, as docker ps --format '{{json .}}' prints it: compact JSON."""
    row = {"ID": container_id, "Image": "nginx:1.27", "Labels": "", "Names": "web", "State": "running", "Status": "Up"}
    return json.dumps(row, separators=(",", ":")) + "\n"


@contextmanager
def cgroup_root(fake_server, files: dict[str, str]) -> Iterator[str]:
    """A cgroup tree of its own under /tmp holding these files (paths relative to it), removed on leaving."""
    root = f"/tmp/cg-{next(_roots)}"
    try:
        for path, text in files.items():
            write = 'mkdir -p "${1%/*}" && cat > "$1"'
            result = fake_server.exec("sh", "-c", write, "sh", f"{root}/{path}", input=text)
            assert result.returncode == 0, result.stderr
        fake_server.exec("chmod", "-R", "a+rX", root)
        yield root
    finally:
        fake_server.exec("rm", "-rf", root)


def listed(fake_server, root: str) -> LiveContainer:
    """The one container of the fixture, as containers.sh run as megoo with this cgroup root lists it."""
    result = fake_server.exec(
        "env", f"MEGOO_CGROUP_ROOT={root}", "sh", "-s", input=CONTAINERS_SCRIPT.decode(), user="megoo"
    )
    output = ScriptResult(exit_status=result.returncode, output=result.stdout.encode(), truncated=False)
    listing = read_containers(output)
    assert isinstance(listing, ContainersListing), (listing, result.stderr)
    assert [container.container_id for container in listing.containers] == [ID]
    return listing.containers[0]


def v2(directory: str) -> dict[str, str]:
    return {
        f"{directory}/cpu.stat": "usage_usec 5000000\nuser_usec 4000000\nsystem_usec 1000000\n",
        f"{directory}/memory.current": "104857600\n",
        f"{directory}/memory.stat": "anon 1000\nfile 2000\ninactive_file 4857600\nactive_file 0\n",
    }


def v1(part: str) -> dict[str, str]:
    return {
        f"cpuacct/{part}/cpuacct.usage": "5000000123\n",
        f"memory/{part}/memory.usage_in_bytes": "104857600\n",
        f"memory/{part}/memory.stat": "cache 1000\ninactive_file 1\ntotal_inactive_file 4857600\n",
    }


@pytest.mark.parametrize(
    "files",
    [
        v2(f"system.slice/docker-{ID}.scope"),
        v2(f"docker/{ID}"),
        v1(f"system.slice/docker-{ID}.scope"),
        v1(f"docker/{ID}"),
    ],
    ids=["v2 systemd", "v2 cgroupfs", "v1 systemd", "v1 cgroupfs"],
)
def test_each_cgroup_place_gives_the_numbers(fake_server, files):
    with fake_server.fixture("docker_ps", docker_ps(ID)), cgroup_root(fake_server, files) as root:
        container = listed(fake_server, root)

    assert (container.cpu_usec, container.memory_bytes) == (5000000, 100000000)


def test_no_cgroup_place_gives_none(fake_server):
    with fake_server.fixture("docker_ps", docker_ps(ID)), cgroup_root(fake_server, {"other/file": ""}) as root:
        container = listed(fake_server, root)

    assert (container.cpu_usec, container.memory_bytes) == (None, None)


async def test_the_fake_server_s_own_cgroup_gives_numbers(fake_server):
    own = own_container_id(fake_server)
    fake_server.clear_tool_log()
    with fake_server.fixture("docker_ps", docker_ps(own)):
        async with client.connect(fake_server.host, fake_server.port, "megoo", fake_server.host_key()) as conn:
            result = await client.run_script(conn, CONTAINERS_SCRIPT, timeout=LIST_TIMEOUT, max_output=MAX_OUTPUT)

    listing = read_containers(result)
    assert isinstance(listing, ContainersListing)
    assert listing.clock > 0
    [container] = listing.containers
    assert container.container_id == own
    assert container.cpu_usec is not None and container.cpu_usec > 0
    assert container.memory_bytes is not None and container.memory_bytes > 0
    assert fake_server.tool_log() == ["docker [ps] [--all] [--no-trunc] [--format] [{{json .}}]"]


async def run(fake_server, user: str = "megoo") -> ScriptResult:
    async with client.connect(fake_server.host, fake_server.port, user, fake_server.host_key()) as conn:
        return await client.run_script(conn, CONTAINERS_SCRIPT, timeout=LIST_TIMEOUT, max_output=MAX_OUTPUT)


async def test_an_account_without_the_sudo_rule_is_denied(fake_server):
    assert read_containers(await run(fake_server, "megoo-nosudo")) == "denied"


async def test_a_server_without_docker_is_not_available(fake_server):
    with fake_server.hidden("/usr/local/bin/docker"):
        assert read_containers(await run(fake_server)) == "not_available"
