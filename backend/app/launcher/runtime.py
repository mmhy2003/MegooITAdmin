"""The launcher's runtime: the few things it asks of Docker, behind a small interface so the door can be tested without
Docker. DockerRuntime never pulls an image, and turns each Docker failure into one of three errors."""

import asyncio
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import aiodocker
import aiohttp
from aiodocker.exceptions import DockerError

from app.launcher.shape import LABEL

COMPOSE_PROJECT = "com.docker.compose.project"
COMPOSE_NETWORK = "com.docker.compose.network"
GATEWAY_MODE = "com.docker.network.bridge.gateway_mode_ipv4"
# aiodocker's own status for a request that never reached the engine.
NO_CONNECTION = 900


class DockerUnavailable(Exception):
    """The Docker socket is missing, refused or closed."""


class AlreadyRunning(Exception):
    """A sandbox of that name exists already."""


class RuntimeFailed(Exception):
    """Docker answered with an error."""


@dataclass(frozen=True)
class NetworkFacts:
    name: str
    internal: bool
    isolated: bool  # Options[GATEWAY_MODE] == "isolated": the host has no address on it


class Sandbox(Protocol):
    async def write(self, data: bytes) -> None: ...

    async def read(self) -> tuple[int, bytes] | None:
        """(1 for stdout or 2 for stderr, data); None at the end."""
        ...

    async def exit_code(self) -> int: ...


class Runtime(Protocol):
    async def engine_version(self) -> str: ...

    async def own_project(self) -> str:
        """The Compose project of the launcher's own container."""
        ...

    async def network(self, project: str, name: str) -> NetworkFacts | None:
        """The project's network of that Compose name, or None."""
        ...

    async def image_present(self, image: str) -> bool:
        """Never pulls."""
        ...

    async def count(self, project: str) -> int:
        """The project's running sandboxes."""
        ...

    async def sweep(self, project: str) -> int:
        """Removes every sandbox of the project, running or not, and says how many."""
        ...

    async def start(self, name: str, config: dict) -> Sandbox: ...

    async def remove(self, name: str) -> None:
        """A missing container is fine."""
        ...

    async def close(self) -> None: ...


@contextmanager
def _mapped(*, on_conflict: type[Exception] = RuntimeFailed) -> Iterator[None]:
    try:
        yield
    except DockerError as exc:
        if exc.status == NO_CONNECTION:
            raise DockerUnavailable(exc.message) from exc
        if exc.status == 409:
            raise on_conflict(exc.message) from exc
        raise RuntimeFailed(f"Docker answered {exc.status}: {exc.message}") from exc
    except (aiohttp.ClientConnectorError, OSError) as exc:
        raise DockerUnavailable(str(exc)) from exc


class DockerSandbox:
    def __init__(self, stream: Any, waiting: asyncio.Task) -> None:
        self._stream = stream
        self._waiting = waiting

    async def write(self, data: bytes) -> None:
        with _mapped():
            await self._stream.write_in(data)

    async def read(self) -> tuple[int, bytes] | None:
        with _mapped():
            message = await self._stream.read_out()
        return None if message is None else (message.stream, message.data)

    async def exit_code(self) -> int:
        try:
            with _mapped():
                answer = await self._waiting
        finally:
            await self._stream.close()
        return answer["StatusCode"]


class DockerRuntime:
    def __init__(self, url: str, docker: Any = None) -> None:
        self._docker = docker if docker is not None else aiodocker.Docker(url=url)

    async def engine_version(self) -> str:
        with _mapped():
            return (await self._docker.version())["Version"]

    async def own_project(self) -> str:
        with _mapped():
            info = await self._docker.containers.container(socket.gethostname()).show()
        project = (info.get("Config", {}).get("Labels") or {}).get(COMPOSE_PROJECT)
        if not project:
            raise RuntimeFailed("the launcher must run under Compose")
        return project

    async def network(self, project: str, name: str) -> NetworkFacts | None:
        labels = [f"{COMPOSE_PROJECT}={project}", f"{COMPOSE_NETWORK}={name}"]
        with _mapped():
            found = await self._docker.networks.list(filters={"label": labels})
        if not found:
            return None
        net = found[0]
        options = net.get("Options") or {}
        return NetworkFacts(
            name=net["Name"], internal=bool(net.get("Internal")), isolated=options.get(GATEWAY_MODE) == "isolated"
        )

    async def image_present(self, image: str) -> bool:
        try:
            with _mapped():
                await self._docker.images.inspect(image)
        except RuntimeFailed as exc:
            if isinstance(exc.__cause__, DockerError) and exc.__cause__.status == 404:
                return False
            raise
        return True

    async def count(self, project: str) -> int:
        with _mapped():
            return len(await self._docker.containers.list(filters={"label": [f"{LABEL}={project}"]}))

    async def sweep(self, project: str) -> int:
        with _mapped():
            found = await self._docker.containers.list(all=True, filters={"label": [f"{LABEL}={project}"]})
        for container in found:
            await self.remove(container.id)
        return len(found)

    async def start(self, name: str, config: dict) -> Sandbox:
        with _mapped(on_conflict=AlreadyRunning):
            container = await self._docker.containers.create(config, name=name)
        stream = container.attach(stdin=True, stdout=True, stderr=True)
        waiting: asyncio.Task | None = None
        try:
            with _mapped():
                # Attached before the start, so no output is lost; aiodocker opens the stream only when entered.
                await stream.__aenter__()
                # The sandbox removes itself when it exits, so its exit code is only known to a wait made before.
                waiting = asyncio.create_task(container.wait(condition="next-exit"))
                await asyncio.sleep(0)
                await container.start()
        except BaseException:
            if waiting is not None:
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
            await stream.close()
            raise
        return DockerSandbox(stream, waiting)

    async def remove(self, name: str) -> None:
        try:
            with _mapped():
                await self._docker.containers.container(name).delete(force=True)
        except RuntimeFailed as exc:
            if isinstance(exc.__cause__, DockerError) and exc.__cause__.status in (404, 409):
                return
            raise

    async def close(self) -> None:
        await self._docker.close()
