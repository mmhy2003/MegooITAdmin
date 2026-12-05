"""One server's running process feed: feed.sh on a channel of the server's shared connection, the table of its last
sample, and the publisher of each sample's changes.

Every sample becomes a table of rows, labelled with the server's containers and locked by the protected rules with
the group's names. The changes against the table before it go out on the server's feed channel; the first sample only
makes the table, which a viewer gets whole. When the feed ends, the end and its reason go out: why the server refused
or failed, a server without ps, three samples in a row that do not parse, or output that ended by itself. Nothing is
stored: the table lives in this process only."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from pydantic import BaseModel
from valkey.asyncio import Valkey

from app.inventory.connection import ConnectionRefused
from app.inventory.models import Server
from app.logs.worker.links import Links
from app.processes import parse
from app.processes.labels import label_of
from app.processes.protection import ancestor_accounts, protection_of
from app.processes.protocol import Changes, Ended, Table, encode, feed_channel
from app.ssh import client

logger = logging.getLogger(__name__)
BROKEN_IN_A_ROW = 3


class RunningFeed:
    def __init__(
        self,
        server: Server,
        *,
        links: Links,
        valkey: Valkey,
        names: frozenset[str],
        containers: Mapping[str, str],
        interval: int = 2,
    ):
        self.server_id = server.id
        self.zero_since: float | None = None  # since when the feed's channel has no subscriber
        self.reason: str | None = None  # why it ended, once it has (by itself or through end)
        self.server = server  # the details of its processes are read on its connection too
        self._platform_user = server.connection_settings["username"]
        self._links = links
        self._valkey = valkey
        self._names = names
        self._containers = containers
        self._interval = interval
        self._channel = feed_channel(server.id)
        self._ctl: int | None = None
        self._previous: parse.Sample | None = None
        self._rows: dict[parse.Key, dict] = {}
        self._time = datetime.now(UTC)
        self._ready = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self, on_end: Callable[["RunningFeed"], None]) -> None:
        """Runs the feed; on_end gets it when it ends by itself, not when it is stopped."""
        self._task = asyncio.create_task(self._run(on_end))

    def table(self) -> Table:
        """The last sample's table. The hub fills in request_id and run_id (model_copy) before it sends it."""
        sample = self._previous
        return Table(
            type="table",
            request_id="",
            run_id="",
            time=self._time,
            ctl=self._ctl,
            hidden=sample.header.hidden if sample else False,
            truncated=sample.truncated if sample else False,
            memory_total=sample.header.mem_total if sample else 0,
            processes=list(self._rows.values()),
        )

    def refresh(self, names: frozenset[str], containers: Mapping[str, str]) -> None:
        """The group's protected names and the server's containers, taken from the next sample on."""
        self._names = names
        self._containers = containers

    async def ready(self) -> None:
        """Returns after the first sample, or after the end."""
        await self._ready.wait()

    async def stop(self) -> None:
        """Cancels the feed and waits for its channel to close; publishes nothing. A cancellation of the caller while
        it waits is the caller's own, so it goes on."""
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise

    async def end(self, reason: str) -> None:
        """Stops the feed, then tells the viewers it ended for this reason: nothing of it follows the end."""
        self.reason = reason
        await self.stop()
        await self._publish(Ended(type="ended", reason=reason))

    async def _run(self, on_end: Callable[["RunningFeed"], None]) -> None:
        try:
            ended = Ended(type="ended", reason=await self._follow())
        except ConnectionRefused as refused:
            ended = Ended(type="ended", reason=refused.detail)
        except client.SshFailure as failure:
            ended = Ended(type="ended", reason=failure.reason)
        except Exception:
            logger.exception("The process feed of server %s failed", self.server_id)
            ended = Ended(type="ended", reason="failed")
        finally:
            self._ready.set()
        self.reason = ended.reason  # before the first await: ready()'s waiters read it
        try:
            await self._publish(ended)
        except Exception:  # Valkey failed: nothing more reaches the viewers
            logger.exception("The end of the process feed of server %s cannot be published", self.server_id)
        on_end(self)

    async def _follow(self) -> str:
        """Reads samples until the feed ends, and tells why it ended."""
        async with self._links.use(self.server) as conn:
            try:
                self._ctl = (await client.setup_of(conn)).version
            except client.AccountCheckFailed:  # the table needs no megoo-ctl: only the details and actions do
                self._ctl = None
            samples = parse.Samples()
            broken = 0
            async with client.script_output(conn, parse.FEED_SCRIPT, self._interval) as chunks:
                async for chunk in chunks:
                    for item in samples.feed(chunk):
                        if item == "not_available":
                            return "not_available"
                        if item == "broken":
                            broken += 1
                            if broken == BROKEN_IN_A_ROW:
                                return "failed"
                            continue
                        assert isinstance(item, parse.Sample)
                        broken = 0
                        await self._take(item)
        return "failed"  # the output ended by itself

    async def _take(self, sample: parse.Sample) -> None:
        names, containers, platform_user = self._names, self._containers, self._platform_user
        accounts = ancestor_accounts({raw.pid: (raw.ppid, raw.user) for raw in sample.procs})

        def protect(raw: parse.Raw) -> str | None:
            kernel = parse.kernel_of(raw.pid, raw.ppid)
            return protection_of(
                pid=raw.pid, name=raw.name, user=raw.user, kernel=kernel, platform_user=platform_user, names=names,
                ancestors=accounts.get(raw.pid, frozenset()),
            )

        previous = self._previous
        rows = parse.rows(previous, sample, label=lambda cgroup: label_of(cgroup, containers), protect=protect)
        changed, gone = parse.diff(self._rows, rows)
        self._previous, self._rows, self._time = sample, rows, datetime.now(UTC)
        if previous is None:
            self._ready.set()  # the first table: a viewer gets it whole
            return
        if changed or gone or sample.truncated != previous.truncated:
            await self._publish(
                Changes(type="changes", time=self._time, changed=changed, gone=gone, truncated=sample.truncated)
            )

    async def _publish(self, message: BaseModel) -> None:
        await self._valkey.publish(self._channel, encode(message))
