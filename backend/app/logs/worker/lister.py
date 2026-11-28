"""The logs worker's Lister: it answers the routes' list requests with a server's services or the files that match
its group's patterns.

Anything on the core network can publish on Valkey, so each request is checked again in the database: the server,
and for files the group's patterns, which the request does not carry. One listing runs per (server, list, patterns)
however many ask at once, and a good answer is kept CACHE_SECONDS, so a reopened dialog does not sign in again. At
most MAX_LISTINGS run at once, each within LIST_TIMEOUT, sign-in included, on the server's shared connection. The
answer goes to the request's own listing channel."""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from valkey.asyncio import Valkey
from valkey.exceptions import ValkeyError

from app.inventory.connection import ConnectionRefused
from app.inventory.models import Server
from app.logs import listing
from app.logs.allowlist import patterns_of
from app.logs.listing import UNITS_ARGV, ListedUnit, failure_of, files_argv, parse_files, parse_units
from app.logs.protocol import ListFailed, Listed, ListRequest, encode, listing_channel
from app.logs.worker.links import Links
from app.ssh import client

logger = logging.getLogger(__name__)
LIST_TIMEOUT = 20.0  # seconds: a whole listing, sign-in included
CACHE_SECONDS = 15.0
MAX_LISTINGS = 4

Key = tuple[UUID, str, tuple[str, ...]]


@dataclass(frozen=True)
class Listing:
    units: tuple[ListedUnit, ...] = ()
    files: tuple[str, ...] = ()
    truncated: bool = False


class Lister:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        valkey: Valkey,
        links: Links,
        *,
        max_listings: int = MAX_LISTINGS,
        cache_for: float = CACHE_SECONDS,
        timeout: float = LIST_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._sessions = sessions
        self._valkey = valkey
        self._links = links
        self._slots = asyncio.Semaphore(max_listings)
        self._cache_for = cache_for
        self._timeout = timeout
        self._clock = clock
        self._cache: dict[Key, tuple[float, Listing]] = {}
        self._flights: dict[Key, asyncio.Task[Listing | str]] = {}
        self._tasks: set[asyncio.Task[Listed | ListFailed]] = set()

    def submit(self, request: ListRequest) -> None:
        """Answers the request in a task of its own; the hub never waits for it."""
        task = asyncio.create_task(self.answer(request))
        self._tasks.add(task)
        task.add_done_callback(self._answered)

    async def answer(self, request: ListRequest) -> Listed | ListFailed:
        """Checks, lists (shared and cached), publishes on listing_channel(request.request_id), returns the answer."""
        checked = await self._check(request)
        result: Listing | str
        if isinstance(checked, str):
            result = checked
        elif request.what == "files" and not checked[1]:
            result = Listing()  # no pattern: nothing to list, and no sign-in
        else:
            result = await asyncio.shield(self._flight((checked[0].id, request.what, checked[1]), checked[0]))
        answer: Listed | ListFailed
        if isinstance(result, str):
            answer = ListFailed(type="list_failed", request_id=request.request_id, reason=result)
        else:
            answer = Listed(type="listed", request_id=request.request_id, what=request.what, units=list(result.units),
                            files=list(result.files), truncated=result.truncated)
        try:
            await self._valkey.publish(listing_channel(request.request_id), encode(answer))
        except ValkeyError:
            logger.exception("The listing of request %s cannot be published", request.request_id)
        return answer

    async def stop(self) -> None:
        """Cancels every answer and listing still running and waits for them."""
        running = [*self._tasks, *self._flights.values()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def _flight(self, key: Key, server: Server) -> asyncio.Future[Listing | str]:
        """The key's cached listing, else the one running for it, else a new one."""
        cached = self._cache.get(key)
        if cached is not None and self._clock() - cached[0] < self._cache_for:
            done: asyncio.Future[Listing | str] = asyncio.get_running_loop().create_future()
            done.set_result(cached[1])
            return done
        flight = self._flights.get(key)
        if flight is None:
            flight = self._flights[key] = asyncio.create_task(self._list(server, key[1], key[2]))
            flight.add_done_callback(lambda task: self._landed(key, task))
        return flight

    def _landed(self, key: Key, flight: asyncio.Task[Listing | str]) -> None:
        """Keeps a good listing; a reason is not kept, so the next request tries again."""
        if self._flights.get(key) is flight:
            del self._flights[key]
        if flight.cancelled() or not isinstance(flight.result(), Listing):
            return
        now = self._clock()
        self._cache = {old: kept for old, kept in self._cache.items() if now - kept[0] < self._cache_for}
        self._cache[key] = (now, flight.result())

    def _answered(self, task: asyncio.Task[Listed | ListFailed]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("A list request failed", exc_info=task.exception())

    async def _check(self, request: ListRequest) -> tuple[Server, tuple[str, ...]] | str:
        """The server and, for files, its group's patterns, after the database; otherwise why it may not list."""
        async with self._sessions() as session:
            server = await session.get(Server, request.server_id)
            if server is None:
                return "not_found"
            if server.os != "linux":
                return "not_an_ssh_server"
            if server.host_key is None:
                return "host_key_not_pinned"
            if server.host_key_changed_at is not None:
                return "host_key_changed"
            if request.what == "units":
                return server, ()
            patterns = (await patterns_of(session, [server.server_group_id])).get(server.server_group_id, [])
        return server, tuple(patterns)

    async def _list(self, server: Server, what: str, patterns: tuple[str, ...]) -> Listing | str:
        """One listing on the server's shared connection: the parsed output, or why there is none."""
        argv = list(UNITS_ARGV) if what == "units" else files_argv(patterns)
        try:
            async with self._slots, asyncio.timeout(self._timeout), self._links.use(server) as conn:
                result = await client.run_command(conn, argv, timeout=self._timeout, max_output=listing.MAX_OUTPUT)
        except TimeoutError:
            return "timeout"
        except ConnectionRefused as refused:
            return refused.detail
        except client.SshFailure as failure:
            return failure.reason
        except Exception:
            logger.exception("The %s of server %s cannot be listed", what, server.id)
            return "failed"
        if not result.truncated and (reason := failure_of(result.exit_status)) is not None:
            return reason
        if what == "units":
            units, truncated = parse_units(result.output, cut=result.truncated)
            return Listing(units=tuple(units), truncated=truncated)
        files, truncated = parse_files(result.output, patterns, cut=result.truncated)
        return Listing(files=tuple(files), truncated=truncated)
