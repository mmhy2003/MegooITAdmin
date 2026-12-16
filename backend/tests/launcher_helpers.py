"""Shared helpers of the launcher's tests: a runtime that starts no container and records what it was asked, a sandbox
that echoes its stdin, and the launcher's settings with the probe agent listed under local image names."""

import asyncio

from app.core.config import LauncherSettings
from app.launcher.runtime import NetworkFacts

TOKEN = "launcher-test-token-" + "x" * 20


def launcher_settings(**kw) -> LauncherSettings:
    return LauncherSettings(
        launcher_token=TOKEN, launcher_probe_agent=True, launcher_image_prefix="", launcher_image_tag="dev", **kw
    )


class FakeSandbox:
    """Writes b"warn\\n" to stderr once, then echoes each stdin line to stdout, and exits 0 on the line exit."""

    def __init__(self) -> None:
        self.output: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue()
        self.output.put_nowait((2, b"warn\n"))
        self.pending = b""
        self.code: int | None = None
        self.exited = asyncio.Event()

    async def write(self, data: bytes) -> None:
        self.pending += data
        while b"\n" in self.pending and not self.exited.is_set():
            line, self.pending = self.pending.split(b"\n", 1)
            if line == b"exit":
                self.code = 0
                self.exited.set()
                self.output.put_nowait(None)
            else:
                self.output.put_nowait((1, line + b"\n"))

    async def read(self) -> tuple[int, bytes] | None:
        return await self.output.get()

    async def exit_code(self) -> int:
        await self.exited.wait()
        assert self.code is not None
        return self.code


class FakeRuntime:
    """Starts a FakeSandbox for each start, records (name, config) in started and each removed name. Its fields can
    be set: project, network_facts, images (present ones), running (the count), fail_with (raised by start) and
    version."""

    def __init__(self) -> None:
        self.project = "megooitadmin"
        self.network_facts: NetworkFacts | None = NetworkFacts(
            name="megooitadmin_sandbox", internal=True, isolated=True
        )
        self.images: set[str] = {"megooitadmin-probe-agent:dev"}
        self.running = 0
        self.fail_with: Exception | None = None
        self.version = "28.3.1"
        self.started: list[tuple[str, dict]] = []
        self.sandboxes: list[FakeSandbox] = []
        self.removed: list[str] = []
        self.swept: list[str] = []
        self.closed = False

    async def engine_version(self) -> str:
        return self.version

    async def own_project(self) -> str:
        return self.project

    async def network(self, project: str, name: str) -> NetworkFacts | None:
        return self.network_facts

    async def image_present(self, image: str) -> bool:
        return image in self.images

    async def count(self, project: str) -> int:
        return self.running

    async def sweep(self, project: str) -> int:
        self.swept.append(project)
        swept, self.running = self.running, 0
        return swept

    async def start(self, name: str, config: dict) -> FakeSandbox:
        if self.fail_with is not None:
            raise self.fail_with
        self.started.append((name, config))
        sandbox = FakeSandbox()
        self.sandboxes.append(sandbox)
        return sandbox

    async def remove(self, name: str) -> None:
        self.removed.append(name)

    async def close(self) -> None:
        self.closed = True
