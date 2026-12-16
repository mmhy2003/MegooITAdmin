"""The launcher's runtime over aiodocker, with a stand-in for aiodocker.Docker: Docker's answers become the launcher's
three errors, a missing image or container is an answer and not an error, the stdin and stdout of a sandbox are
attached before it starts, and the fakes the other launcher tests use keep to the same interface."""

import asyncio
import inspect
import socket
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiodocker.exceptions import DockerError
from launcher_helpers import FakeRuntime, FakeSandbox

from app.launcher.runtime import (
    AlreadyRunning,
    DockerRuntime,
    DockerUnavailable,
    NetworkFacts,
    Runtime,
    RuntimeFailed,
    Sandbox,
)
from app.launcher.shape import LABEL

GATEWAY_MODE = "com.docker.network.bridge.gateway_mode_ipv4"


class StubStream:
    def __init__(self, docker: "StubDocker") -> None:
        self.docker = docker
        self.written: list[bytes] = []
        self.out: list[Any] = [SimpleNamespace(stream=1, data=b"hello\n"), None]
        self.closed = False

    async def __aenter__(self) -> "StubStream":
        self.docker.calls.append("attach")
        return self

    async def write_in(self, data: bytes) -> None:
        self.written.append(data)

    async def read_out(self) -> Any:
        return self.out.pop(0)

    async def close(self) -> None:
        self.closed = True


class StubContainer:
    def __init__(self, docker: "StubDocker", name: str, labels: dict[str, str] | None = None) -> None:
        self.docker = docker
        self.id = name
        self.labels = labels or {}

    async def show(self) -> dict:
        self.docker.check("show")
        return {"Name": f"/{self.id}", "Config": {"Labels": self.labels}}

    def attach(self, *, stdin: bool, stdout: bool, stderr: bool) -> StubStream:
        assert stdin and stdout and stderr
        self.docker.stream = StubStream(self.docker)
        return self.docker.stream

    async def wait(self, **kwargs: Any) -> dict:
        self.docker.calls.append(f"wait {kwargs}")
        await self.docker.exited.wait()
        return {"StatusCode": 3}

    async def start(self) -> None:
        self.docker.check("start")
        self.docker.calls.append("start")

    async def delete(self, **kwargs: Any) -> None:
        self.docker.check("delete")
        self.docker.deleted.append((self.id, kwargs))


class StubContainers:
    def __init__(self, docker: "StubDocker") -> None:
        self.docker = docker

    async def create(self, config: dict, *, name: str) -> StubContainer:
        self.docker.check("create")
        self.docker.calls.append(f"create {name}")
        self.docker.created.append(config)
        return StubContainer(self.docker, name)

    def container(self, name: str) -> StubContainer:
        return StubContainer(self.docker, name, self.docker.own_labels)

    async def list(self, **kwargs: Any) -> list[StubContainer]:
        self.docker.check("list")
        self.docker.listed.append(kwargs)
        return [StubContainer(self.docker, name) for name in self.docker.containers_found]


class StubImages:
    def __init__(self, docker: "StubDocker") -> None:
        self.docker = docker

    async def inspect(self, name: str) -> dict:
        self.docker.inspected.append(name)
        self.docker.check("inspect")
        return {"Id": "sha256:0"}


class StubNetworks:
    def __init__(self, docker: "StubDocker") -> None:
        self.docker = docker

    async def list(self, *, filters: dict) -> list[dict]:
        self.docker.check("networks")
        self.docker.network_filters.append(filters)
        return self.docker.networks_found


class StubDocker:
    """Stands in for aiodocker.Docker. `fail[op] = error` makes that operation raise it."""

    def __init__(self) -> None:
        self.containers = StubContainers(self)
        self.images = StubImages(self)
        self.networks = StubNetworks(self)
        self.fail: dict[str, BaseException] = {}
        self.calls: list[str] = []
        self.created: list[dict] = []
        self.deleted: list[tuple[str, dict]] = []
        self.listed: list[dict] = []
        self.inspected: list[str] = []
        self.network_filters: list[dict] = []
        self.containers_found: list[str] = []
        self.networks_found: list[dict] = []
        self.own_labels = {"com.docker.compose.project": "megooitadmin"}
        self.exited = asyncio.Event()
        self.stream: StubStream | None = None
        self.closed = False

    def check(self, op: str) -> None:
        if op in self.fail:
            raise self.fail[op]

    async def version(self) -> dict:
        self.check("version")
        return {"Version": "28.3.1"}

    async def close(self) -> None:
        self.closed = True


def no_socket() -> aiohttp.ClientConnectorError:
    key = SimpleNamespace(host="docker", port=None, ssl=None)
    return aiohttp.ClientConnectorError(key, OSError(2, "No such file or directory"))


def runtime_over(docker: StubDocker) -> DockerRuntime:
    return DockerRuntime("unix:///var/run/docker.sock", docker=docker)


def _signature(cls: type, name: str) -> list[str]:
    return list(inspect.signature(getattr(cls, name)).parameters)


@pytest.mark.parametrize(
    ("protocol", "classes"), [(Runtime, [FakeRuntime, DockerRuntime]), (Sandbox, [FakeSandbox])]
)
def test_the_fakes_and_docker_keep_to_the_interface(protocol, classes):
    names = [name for name in vars(protocol) if not name.startswith("_")]
    assert names
    for cls in classes:
        for name in names:
            assert inspect.iscoroutinefunction(getattr(cls, name)), (cls, name)
            assert _signature(cls, name) == _signature(protocol, name), (cls, name)


async def test_the_engine_version_and_the_own_project_come_from_docker(monkeypatch):
    docker = StubDocker()
    monkeypatch.setattr(socket, "gethostname", lambda: "launcher-1")
    runtime = runtime_over(docker)
    assert await runtime.engine_version() == "28.3.1"
    assert await runtime.own_project() == "megooitadmin"
    await runtime.close()
    assert docker.closed


async def test_a_launcher_outside_compose_is_refused():
    docker = StubDocker()
    docker.own_labels = {}
    with pytest.raises(RuntimeFailed, match="the launcher must run under Compose"):
        await runtime_over(docker).own_project()


async def test_create_answering_409_is_already_running_and_500_a_failed_start():
    docker = StubDocker()
    docker.fail["create"] = DockerError(409, "Conflict. The container name is already in use")
    with pytest.raises(AlreadyRunning):
        await runtime_over(docker).start("megooitadmin-sandbox-1", {"Image": "probe"})
    docker.fail["create"] = DockerError(500, "boom")
    with pytest.raises(RuntimeFailed):
        await runtime_over(docker).start("megooitadmin-sandbox-1", {"Image": "probe"})


async def test_a_409_other_than_on_create_is_a_failed_start():
    docker = StubDocker()
    docker.fail["start"] = DockerError(409, "container is marked for removal")
    with pytest.raises(RuntimeFailed):
        await runtime_over(docker).start("megooitadmin-sandbox-1", {"Image": "probe"})


CALLS = {
    "version": lambda r: r.engine_version(),
    "show": lambda r: r.own_project(),
    "networks": lambda r: r.network("megooitadmin", "sandbox"),
    "inspect": lambda r: r.image_present("probe:dev"),
    "list": lambda r: r.count("megooitadmin"),
    "create": lambda r: r.start("megooitadmin-sandbox-1", {}),
    "start": lambda r: r.start("megooitadmin-sandbox-1", {}),
    "delete": lambda r: r.remove("megooitadmin-sandbox-1"),
}


@pytest.mark.parametrize("op", list(CALLS))
@pytest.mark.parametrize("error", [no_socket, lambda: OSError(13, "Permission denied"), lambda: DockerError(900, "x")])
async def test_no_way_to_docker_is_docker_unavailable(op, error):
    docker = StubDocker()
    docker.fail[op] = error()
    with pytest.raises(DockerUnavailable):
        await CALLS[op](runtime_over(docker))


async def test_sweep_without_docker_is_docker_unavailable():
    docker = StubDocker()
    docker.fail["list"] = no_socket()
    with pytest.raises(DockerUnavailable):
        await runtime_over(docker).sweep("megooitadmin")


async def test_an_image_is_only_looked_at_and_a_404_means_absent():
    docker = StubDocker()
    runtime = runtime_over(docker)
    assert await runtime.image_present("megooitadmin-probe-agent:dev") is True
    docker.fail["inspect"] = DockerError(404, "No such image")
    assert await runtime.image_present("megooitadmin-probe-agent:dev") is False
    docker.fail["inspect"] = DockerError(500, "boom")
    with pytest.raises(RuntimeFailed):
        await runtime.image_present("megooitadmin-probe-agent:dev")
    assert docker.inspected == ["megooitadmin-probe-agent:dev"] * 3


@pytest.mark.parametrize("status", [404, 409])
async def test_remove_forces_and_a_gone_or_going_container_is_fine(status):
    docker = StubDocker()
    runtime = runtime_over(docker)
    await runtime.remove("megooitadmin-sandbox-1")
    assert docker.deleted == [("megooitadmin-sandbox-1", {"force": True})]
    docker.fail["delete"] = DockerError(status, "gone")
    await runtime.remove("megooitadmin-sandbox-1")
    docker.fail["delete"] = DockerError(500, "boom")
    with pytest.raises(RuntimeFailed):
        await runtime.remove("megooitadmin-sandbox-1")


async def test_count_and_sweep_only_see_the_projects_sandboxes():
    docker = StubDocker()
    docker.containers_found = ["a", "b"]
    runtime = runtime_over(docker)
    assert await runtime.count("megooitadmin") == 2
    assert await runtime.sweep("megooitadmin") == 2
    label = {"label": [f"{LABEL}=megooitadmin"]}
    assert docker.listed == [{"filters": label}, {"all": True, "filters": label}]
    assert docker.deleted == [("a", {"force": True}), ("b", {"force": True})]


@pytest.mark.parametrize(
    ("options", "internal", "isolated"),
    [({GATEWAY_MODE: "isolated"}, True, True), ({}, True, False), (None, False, False)],
)
async def test_network_reads_isolated_from_the_options(options, internal, isolated):
    docker = StubDocker()
    docker.networks_found = [{"Name": "megooitadmin_sandbox", "Internal": internal, "Options": options}]
    facts = await runtime_over(docker).network("megooitadmin", "sandbox")
    assert facts == NetworkFacts(name="megooitadmin_sandbox", internal=internal, isolated=isolated)
    assert docker.network_filters == [
        {"label": ["com.docker.compose.project=megooitadmin", "com.docker.compose.network=sandbox"]}
    ]


async def test_a_missing_network_is_none():
    assert await runtime_over(StubDocker()).network("megooitadmin", "sandbox") is None


async def test_start_attaches_and_waits_before_the_container_starts():
    docker = StubDocker()
    config = {"Image": "megooitadmin-probe-agent:dev"}
    sandbox = await runtime_over(docker).start("megooitadmin-sandbox-1", config)
    assert docker.created == [config]
    assert docker.calls == ["create megooitadmin-sandbox-1", "attach", "wait {'condition': 'next-exit'}", "start"]

    await sandbox.write(b"hi\n")
    assert docker.stream.written == [b"hi\n"]
    assert await sandbox.read() == (1, b"hello\n")
    assert await sandbox.read() is None
    docker.exited.set()
    assert await sandbox.exit_code() == 3
    assert docker.stream.closed


async def test_a_failed_start_leaves_no_stream_or_wait_behind():
    docker = StubDocker()
    docker.fail["start"] = DockerError(500, "boom")
    with pytest.raises(RuntimeFailed):
        await runtime_over(docker).start("megooitadmin-sandbox-1", {})
    assert docker.stream.closed
    assert [task for task in asyncio.all_tasks() if task is not asyncio.current_task()] == []


async def test_the_fake_sandbox_echoes_warns_once_and_exits_on_exit():
    runtime = FakeRuntime()
    sandbox = await runtime.start("megooitadmin-sandbox-1", {"Image": "probe"})
    assert runtime.started == [("megooitadmin-sandbox-1", {"Image": "probe"})]
    await sandbox.write(b"one\ntw")
    await sandbox.write(b"o\nexit\n")
    assert [await sandbox.read() for _ in range(4)] == [(2, b"warn\n"), (1, b"one\n"), (1, b"two\n"), None]
    assert await sandbox.exit_code() == 0
    await runtime.remove("megooitadmin-sandbox-1")
    assert runtime.removed == ["megooitadmin-sandbox-1"]
