"""The process hub, inside the logs worker: it answers the sockets' watch requests and keeps one running feed per
watched server.

Anything on the core network can publish on Valkey, so each request is checked again in the database: the server
must exist, be a Linux server and have a pinned, unchanged host key. A feed already running is shared: the new viewer
gets the table it holds, and the feed takes the group's protected names and the server's containers afresh. Each
request is answered in a task of its own, so a server slow to give its first table delays no other server; a feed is
looked up and started without a pause in between, so two requests for one new feed start one channel. Every
count_every seconds the hub asks Valkey how many subscribers each feed's channel has; a feed without one for
close_after seconds stops. Every recheck_every seconds a feed whose server is gone ends, and the others take fresh
names and containers. The feeds share the logs hub's connections (Links), and the logs hub says the worker is alive
with the run id both answer with. A details request goes to Details, and a listing or log-line request to the Lister,
each of which answers it in a task of its own."""

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from valkey.asyncio import Valkey

from app.checks.models import Container
from app.inventory.models import Server
from app.logs.worker.links import Links
from app.processes.protected import names_of
from app.processes.protocol import (
    REQUEST,
    REQUESTS,
    DetailsRequest,
    ListingRequest,
    Refused,
    Table,
    UnitLinesRequest,
    WatchRequest,
    encode,
    feed_channel,
    viewer_channel,
)
from app.processes.worker.details import Details
from app.processes.worker.feed import RunningFeed
from app.processes.worker.lister import Lister, refusal_of

logger = logging.getLogger(__name__)
READY_TIMEOUT = 10.0  # seconds a watch request waits for a new feed's first table


@dataclass(frozen=True)
class Timings:
    count_every: float = 1.0
    close_after: float = 5.0
    recheck_every: float = 30.0


class ProcessHub:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        valkey: Valkey,
        *,
        links: Links,
        run_id: str,
        timings: Timings = Timings(),
        details: Details | None = None,
        lister: Lister | None = None,
    ):
        self.run_id = run_id
        self.running: dict[UUID, RunningFeed] = {}
        self._sessions = sessions
        self._valkey = valkey
        self._links = links
        self._timings = timings
        self._details = details or Details(self.running.get, valkey, links)
        self._lister = lister or Lister(sessions, valkey, links)
        self._answering: set[asyncio.Task[Table | Refused]] = set()

    async def run(self) -> None:
        """Listens, counts and rechecks until cancelled. A Valkey error ends it."""
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._listen())
            tasks.create_task(self._count())
            tasks.create_task(self._recheck())

    async def handle(self, request: WatchRequest) -> Table | Refused:
        """Answers the request on the socket's viewer channel: the feed's table, or refused."""
        answer = await self._open(request)
        await self._valkey.publish(viewer_channel(request.socket_id), encode(answer))
        return answer

    async def stop(self) -> None:
        """Cancels the requests, details and listings still waiting, stops every running feed and waits until their
        channels have closed."""
        await self._cancel_answers()
        await self._details.stop()
        await self._lister.stop()
        stopping = list(self.running.values())
        self.running.clear()
        await asyncio.gather(*(feed.stop() for feed in stopping))

    async def _cancel_answers(self) -> None:
        answering = list(self._answering)
        for task in answering:
            task.cancel()
        await asyncio.gather(*answering, return_exceptions=True)

    async def _open(self, request: WatchRequest) -> Table | Refused:
        async with self._sessions() as session:
            server = await session.get(Server, request.server_id)
            reason = refusal_of(server)
            if reason is not None:
                return Refused(type="refused", request_id=request.request_id, reason=reason)
            assert server is not None
            names = (await names_of(session, [server.server_group_id])).get(server.server_group_id, frozenset())
            containers = (await _containers_of(session, [server.id])).get(server.id, {})
        feed = self.running.get(server.id)
        if feed is None:
            feed = RunningFeed(server, links=self._links, valkey=self._valkey, names=names, containers=containers)
            self.running[server.id] = feed
            feed.start(self._ended)
        else:
            feed.refresh(names, containers)
        try:
            async with asyncio.timeout(READY_TIMEOUT):
                await feed.ready()
        except TimeoutError:
            return Refused(type="refused", request_id=request.request_id, reason="timeout")
        if feed.reason is not None or self.running.get(server.id) is not feed:  # it ended, or was stopped
            return Refused(type="refused", request_id=request.request_id, reason=feed.reason or "failed")
        return feed.table().model_copy(update={"request_id": request.request_id, "run_id": self.run_id})

    def _ended(self, feed: RunningFeed) -> None:
        if self.running.get(feed.server_id) is feed:
            del self.running[feed.server_id]

    async def _listen(self) -> None:
        pubsub = self._valkey.pubsub()
        try:
            await pubsub.subscribe(REQUESTS)
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message is None:
                    continue
                try:
                    request = REQUEST.validate_json(message["data"])
                except ValidationError as error:
                    logger.warning("Skipped a bad request: %s", error.errors(include_input=False))
                    continue
                match request:
                    case WatchRequest():
                        task = asyncio.create_task(self.handle(request))
                        self._answering.add(task)
                        task.add_done_callback(self._answered)
                    case DetailsRequest():
                        self._details.submit(request)
                    case ListingRequest() | UnitLinesRequest():
                        self._lister.submit(request)
        finally:
            await self._cancel_answers()
            await pubsub.aclose()

    def _answered(self, task: asyncio.Task[Table | Refused]) -> None:
        self._answering.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("A watch request failed", exc_info=task.exception())

    async def _count(self) -> None:
        while True:
            if self.running:
                ids = list(self.running)
                counts = dict(await self._valkey.pubsub_numsub(*(feed_channel(server_id) for server_id in ids)))
                now = time.monotonic()
                for server_id in ids:
                    feed = self.running.get(server_id)
                    if feed is None:
                        continue
                    if counts.get(feed_channel(server_id).encode(), 0) > 0:
                        feed.zero_since = None
                    elif feed.zero_since is None:
                        feed.zero_since = now
                    elif now - feed.zero_since >= self._timings.close_after:
                        del self.running[server_id]
                        await feed.stop()
            await asyncio.sleep(self._timings.count_every)

    async def _recheck(self) -> None:
        while True:
            await asyncio.sleep(self._timings.recheck_every)
            if self.running:
                await self._recheck_once()

    async def _recheck_once(self) -> None:
        """Ends the feeds whose server is gone (not_found); the others take fresh names and containers."""
        checked = list(self.running.values())
        async with self._sessions() as session:
            ids = {feed.server_id for feed in checked}
            servers: dict[UUID, Server] = {
                server.id: server for server in await session.scalars(select(Server).where(Server.id.in_(ids)))
            }
            names = await names_of(session, {server.server_group_id for server in servers.values()})
            containers = await _containers_of(session, servers)
        for feed in checked:
            server = servers.get(feed.server_id)
            if server is not None:
                feed.refresh(names.get(server.server_group_id, frozenset()), containers.get(server.id, {}))
            elif self.running.get(feed.server_id) is feed:
                del self.running[feed.server_id]
                await feed.end("not_found")


async def _containers_of(session: AsyncSession, server_ids: Iterable[UUID]) -> dict[UUID, dict[str, str]]:
    """Each asked server's containers, {container_id: name}; a server without any is absent."""
    query = select(Container.server_id, Container.container_id, Container.name).where(
        Container.server_id.in_(list(server_ids))
    )
    containers: dict[UUID, dict[str, str]] = {}
    for server_id, container_id, name in await session.execute(query):
        containers.setdefault(server_id, {})[container_id] = name
    return containers
