"""The process hub's Lister: it answers the routes' listing and log-line requests with a server's units, its
containers with their CPU time and memory, or a unit's last log lines.

Anything on the core network can publish on Valkey, so each request is checked again in the database (refusal_of).
One read runs per (server, what, unit) however many ask at once, and a good answer is kept cache_for seconds, so
several viewers of one server share one read; a shared answer keeps the time it was read. At most max_listings run at
once, each within timeout, sign-in included, on the server's shared connection (Links.use). The answer goes to the
request's own listing channel."""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from valkey.asyncio import Valkey
from valkey.exceptions import ValkeyError

from app.inventory.connection import ConnectionRefused
from app.inventory.models import Server
from app.logs.worker.links import Links
from app.processes.listing import (
    CONTAINERS_SCRIPT,
    LIST_TIMEOUT,
    MAX_OUTPUT,
    UNITS_SCRIPT,
    ContainersListing,
    LogLine,
    UnitsListing,
    lines_argv,
    read_containers,
    read_lines,
    read_units,
)
from app.processes.protocol import (
    ContainersListed,
    ListingFailed,
    ListingRequest,
    UnitLinesRead,
    UnitLinesRequest,
    UnitsListed,
    encode,
    listing_channel,
)
from app.ssh import client

logger = logging.getLogger(__name__)
CACHE_SECONDS = 2.0  # a read shared by the requests that follow it
MAX_LISTINGS = 4

Key = tuple[UUID, str, str | None]  # server, "units" | "containers" | "lines", the unit for lines
Answer = UnitsListed | ContainersListed | UnitLinesRead | ListingFailed


@dataclass(frozen=True)
class Read:
    read_at: datetime
    found: UnitsListing | ContainersListing | tuple[LogLine, ...]


def refusal_of(server: Server | None) -> str | None:
    """Why the hub may not read the server, or None when it may."""
    if server is None:
        return "not_found"
    if server.os != "linux":
        return "not_an_ssh_server"
    if server.host_key is None:
        return "host_key_not_pinned"
    if server.host_key_changed_at is not None:
        return "host_key_changed"
    return None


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
        self._cache: dict[Key, tuple[float, Read]] = {}
        self._flights: dict[Key, asyncio.Task[Read | str]] = {}
        self._tasks: set[asyncio.Task[Answer]] = set()

    def submit(self, request: ListingRequest | UnitLinesRequest) -> None:
        """Answers the request in a task of its own; the hub never waits for it."""
        task = asyncio.create_task(self.answer(request))
        self._tasks.add(task)
        task.add_done_callback(self._answered)

    async def answer(self, request: ListingRequest | UnitLinesRequest) -> Answer:
        """Checks, reads (shared and cached), publishes on listing_channel(request.request_id), returns the answer."""
        async with self._sessions() as session:
            server = await session.get(Server, request.server_id)
        reason = refusal_of(server)
        if reason is not None:
            result: Read | str = reason
        else:
            assert server is not None
            if isinstance(request, UnitLinesRequest):
                key: Key = (server.id, "lines", request.unit)
            else:
                key = (server.id, request.what, None)
            result = await asyncio.shield(self._flight(key, server))
        answer = _answer(request.request_id, result)
        try:
            await self._valkey.publish(listing_channel(request.request_id), encode(answer))
        except ValkeyError:
            logger.exception("The answer of listing request %s cannot be published", request.request_id)
        return answer

    async def stop(self) -> None:
        """Cancels every answer and read still running and waits for them."""
        running = [*self._tasks, *self._flights.values()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def _flight(self, key: Key, server: Server) -> asyncio.Future[Read | str]:
        """The key's cached read, else the one running for it, else a new one."""
        cached = self._cache.get(key)
        if cached is not None and self._clock() - cached[0] < self._cache_for:
            done: asyncio.Future[Read | str] = asyncio.get_running_loop().create_future()
            done.set_result(cached[1])
            return done
        flight = self._flights.get(key)
        if flight is None:
            flight = self._flights[key] = asyncio.create_task(self._read(server, key[1], key[2]))
            flight.add_done_callback(lambda task: self._landed(key, task))
        return flight

    def _landed(self, key: Key, flight: asyncio.Task[Read | str]) -> None:
        """Keeps a good read; a reason is not kept, so the next request tries again."""
        if self._flights.get(key) is flight:
            del self._flights[key]
        if flight.cancelled() or not isinstance(flight.result(), Read):
            return
        now = self._clock()
        self._cache = {old: kept for old, kept in self._cache.items() if now - kept[0] < self._cache_for}
        self._cache[key] = (now, flight.result())

    def _answered(self, task: asyncio.Task[Answer]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("A listing request failed", exc_info=task.exception())

    async def _read(self, server: Server, what: str, unit: str | None) -> Read | str:
        """One read on the server's shared connection: what it found, or why there is nothing."""
        read_at = datetime.now(UTC)
        found: UnitsListing | ContainersListing | list[LogLine] | str
        try:
            async with self._slots, asyncio.timeout(self._timeout), self._links.use(server) as conn:
                if what == "units":
                    result = await client.run_script(conn, UNITS_SCRIPT, timeout=self._timeout, max_output=MAX_OUTPUT)
                    found = read_units(result)
                elif what == "containers":
                    result = await client.run_script(
                        conn, CONTAINERS_SCRIPT, timeout=self._timeout, max_output=MAX_OUTPUT
                    )
                    found = read_containers(result)
                else:
                    assert unit is not None
                    result = await client.run_command(
                        conn, lines_argv(unit), timeout=self._timeout, max_output=MAX_OUTPUT
                    )
                    found = read_lines(result, read_at)
        except TimeoutError:
            return "timeout"
        except ConnectionRefused as refused:
            return refused.detail
        except client.SshFailure as failure:
            return failure.reason
        except Exception:
            logger.exception("The %s of server %s cannot be read", what, server.id)
            return "failed"
        if isinstance(found, str):
            return found
        return Read(read_at=read_at, found=tuple(found) if isinstance(found, list) else found)


def _answer(request_id: str, result: Read | str) -> Answer:
    if isinstance(result, str):
        return ListingFailed(type="listing_failed", request_id=request_id, reason=result)
    found = result.found
    if isinstance(found, UnitsListing):
        return UnitsListed(type="units_listed", request_id=request_id, read_at=result.read_at,
                           truncated=found.truncated, units=list(found.units))
    if isinstance(found, ContainersListing):
        return ContainersListed(type="containers_listed", request_id=request_id, read_at=result.read_at,
                                clock=found.clock, containers=list(found.containers))
    return UnitLinesRead(type="unit_lines_read", request_id=request_id, read_at=result.read_at, lines=list(found))
