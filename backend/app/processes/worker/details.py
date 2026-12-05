"""The process hub's Details: it answers a viewer's details request with one process's listening TCP ports and open
file count, read on request only, never every sample.

The request names a process by its PID and start time, and the server's running feed is the check: without a feed
the viewer is not watching, and a process that is not in the feed's table is gone. Both are read as root through
megoo-ctl 2 (`ports` and `files <pid>`), so a server still on version 1 gets neither. A server without ss gets no
ports and still its file count. At most `slots` details are read at once, each within `timeout`, sign-in included,
on the server's shared connection. The answer goes to the viewer's own channel. The environment of a process is
never read."""

import asyncio
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from valkey.asyncio import Valkey
from valkey.exceptions import ValkeyError

from app.inventory.connection import ConnectionRefused
from app.logs.worker.links import Links
from app.processes.protocol import Details as DetailsAnswer
from app.processes.protocol import DetailsFailed, DetailsRequest, Port, encode, viewer_channel
from app.processes.worker.feed import RunningFeed
from app.ssh import client
from app.ssh.client import CTL

logger = logging.getLogger(__name__)
DETAILS_TIMEOUT = 10.0  # seconds: both reads, sign-in included
MAX_READS = 4
MAX_OUTPUT = 1_048_576
CTL_DETAILS = 2  # the megoo-ctl version that reads ports and files
NOT_FOUND = 127  # the shell's exit when ss is missing
GONE = 3  # megoo-ctl's exit when the process is gone


class Details:
    def __init__(
        self,
        feeds: Callable[[UUID], RunningFeed | None],
        valkey: Valkey,
        links: Links,
        *,
        timeout: float = DETAILS_TIMEOUT,
        slots: int = MAX_READS,
    ):
        self._feeds = feeds
        self._valkey = valkey
        self._links = links
        self._timeout = timeout
        self._slots = asyncio.Semaphore(slots)
        self._tasks: set[asyncio.Task[None]] = set()

    def submit(self, request: DetailsRequest) -> None:
        """Answers the request in a task of its own; the hub never waits for it."""
        task = asyncio.create_task(self.answer(request))
        self._tasks.add(task)
        task.add_done_callback(self._answered)

    async def answer(self, request: DetailsRequest) -> None:
        """Reads the process's details and publishes them, or why there are none, on the viewer's channel."""
        answer = await self._read(request)
        try:
            await self._valkey.publish(viewer_channel(request.socket_id), encode(answer))
        except ValkeyError:
            logger.exception("The details of request %s cannot be published", request.request_id)

    async def stop(self) -> None:
        """Cancels every answer still running and waits for them."""
        running = list(self._tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def _answered(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("A details request failed", exc_info=task.exception())

    async def _read(self, request: DetailsRequest) -> DetailsAnswer | DetailsFailed:
        def failed(reason: str) -> DetailsFailed:
            return DetailsFailed(
                type="details_failed",
                request_id=request.request_id,
                pid=request.pid,
                start=request.start,
                reason=reason,
            )

        feed = self._feeds(request.server_id)
        if feed is None:
            return failed("not_watching")
        table = feed.table()
        if not any(row["pid"] == request.pid and row["start"] == request.start for row in table.processes):
            return failed("process_gone")
        ports: list[dict] | None = None
        files: int | None = None
        if table.ctl is not None and table.ctl >= CTL_DETAILS:
            try:
                async with self._slots, asyncio.timeout(self._timeout), self._links.use(feed.server) as conn:
                    counted = await self._run(conn, ["files", str(request.pid)])
                    if counted.exit_status == GONE:
                        return failed("process_gone")
                    if counted.exit_status != 0:
                        return failed("failed")
                    files = int(counted.output.decode().strip())
                    listed = await self._run(conn, ["ports"])
                    if listed.exit_status not in (0, NOT_FOUND):
                        return failed("failed")
                    if listed.exit_status == 0:
                        ports = ports_of(listed.output, request.pid)
            except TimeoutError:
                return failed("timeout")
            except ConnectionRefused as refused:
                return failed(refused.detail)
            except client.SshFailure as failure:
                return failed(failure.reason)
            except Exception:
                logger.exception("The details of process %s on server %s cannot be read", request.pid, feed.server_id)
                return failed("failed")
        return DetailsAnswer(
            type="details",
            request_id=request.request_id,
            pid=request.pid,
            start=request.start,
            ports=[Port(**port) for port in ports] if ports is not None else None,
            files=files,
            read_at=datetime.now(UTC),
        )

    async def _run(self, conn: client.Connection, args: list[str]) -> client.ScriptResult:
        return await client.run_command(conn, ["sudo", "-n", CTL, *args], timeout=self._timeout, max_output=MAX_OUTPUT)


def ports_of(output: bytes, pid: int) -> list[dict]:
    """The listening addresses of this process in the output of `ss -H -tlnp`: the lines whose users hold pid=<pid>,
    as {address, port}, each once, by port then address. An IPv6 address loses its brackets; lines it cannot read are
    skipped."""
    owner = re.compile(rf"\bpid={pid},")
    found: set[tuple[str, int]] = set()
    for line in output.decode(errors="replace").splitlines():
        fields = line.split()
        if len(fields) < 6 or not owner.search(" ".join(fields[5:])):
            continue
        address, colon, port = fields[3].rpartition(":")
        if not colon or not address or not port.isdigit():
            continue
        if address.startswith("[") and address.endswith("]"):
            address = address[1:-1]
        found.add((address, int(port)))
    return [{"address": address, "port": port} for address, port in sorted(found, key=lambda item: (item[1], item[0]))]
