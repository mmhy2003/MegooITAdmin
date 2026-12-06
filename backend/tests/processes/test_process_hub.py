"""The process hub against the fake server and a real Valkey: it checks each watch request again in the database,
shares one feed between its viewers, refuses what it must, stops a feed without viewers, ends a feed whose server is
gone, answers each request on its own so a slow feed delays no other server, and shares the server's connection with
the logs hub."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from app.core.valkey import valkey_client
from app.inventory.models import Server
from app.logs.protocol import OpenRequest, Opened
from app.logs.sources import JournalSource, source_key
from app.logs.worker.hub import Hub
from app.logs.worker.links import Links
from app.processes.protocol import (
    LISTING,
    ON_FEED,
    REQUESTS,
    TO_VIEWER,
    Ended,
    ListingRequest,
    Refused,
    Table,
    UnitsListed,
    WatchRequest,
    encode,
    feed_channel,
    listing_channel,
    viewer_channel,
)
import app.processes.worker.hub as hub_module
from app.processes.worker.feed import RunningFeed
from app.processes.worker.hub import ProcessHub, Timings
from collector_helpers import eventually, pinned_server
from conftest import owner_session

FAST = Timings(count_every=0.1, close_after=0.5, recheck_every=0.5)


@pytest.fixture
async def valkey():
    client = valkey_client()
    yield client
    await client.aclose()


async def counted(valkey, channel: str) -> bool:
    return dict(await valkey.pubsub_numsub(channel)).get(channel.encode(), 0) > 0


@asynccontextmanager
async def hub_running(sessions, valkey, links: Links | None = None) -> AsyncIterator[ProcessHub]:
    """The hub running while inside, listening once inside; leaving stops it and its feeds."""
    hub = ProcessHub(sessions, valkey, links=links or Links(), run_id="b" * 32, timings=FAST)
    task = asyncio.create_task(hub.run())
    try:
        await eventually(lambda: counted(valkey, REQUESTS), timeout=5)
        yield hub
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await hub.stop()


class Viewer:
    """A processes socket's part of the protocol: its viewer channel and the feed channel it watches, collected."""

    def __init__(self, valkey):
        self.socket_id = uuid4().hex
        self.answers: list = []
        self.on_feed: list = []
        self._valkey = valkey
        self._pubsub = valkey.pubsub()
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "Viewer":
        await self._pubsub.subscribe(viewer_channel(self.socket_id))
        await eventually(lambda: counted(self._valkey, viewer_channel(self.socket_id)), timeout=5)
        self._task = asyncio.create_task(self._collect())
        return self

    async def __aexit__(self, *exc) -> None:
        assert self._task is not None
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        await self._pubsub.aclose()

    async def _collect(self) -> None:
        while True:
            message = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message is None:
                continue
            if message["channel"].decode() == viewer_channel(self.socket_id):
                self.answers.append(TO_VIEWER.validate_json(message["data"]))
            else:
                self.on_feed.append(ON_FEED.validate_json(message["data"]))

    async def watch(self, server_id: UUID) -> Table | Refused:
        """Watches the server's feed channel, then asks for its table, and returns the answer."""
        await self._pubsub.subscribe(feed_channel(server_id))
        await eventually(lambda: counted(self._valkey, feed_channel(server_id)), timeout=5)
        request_id = uuid4().hex
        request = WatchRequest(type="watch", socket_id=self.socket_id, request_id=request_id, server_id=server_id)
        await self._valkey.publish(REQUESTS, encode(request))
        await eventually(lambda: any(answer.request_id == request_id for answer in self.answers), timeout=15)
        return next(answer for answer in self.answers if answer.request_id == request_id)

    async def leave(self, server_id: UUID) -> None:
        await self._pubsub.unsubscribe(feed_channel(server_id))


async def test_a_watch_request_is_answered_with_the_table(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "phub-table")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        answer = await viewer.watch(server.id)

        assert isinstance(answer, Table)
        assert answer.run_id == "b" * 32
        assert answer.ctl == 2
        assert any(row["pid"] == 1 and row["protected"] == "pid_1" for row in answer.processes)
        assert list(hub.running) == [server.id]


async def test_a_second_viewer_gets_the_table_without_a_second_feed_or_sign_in(
    clean_auth, logs_sessions, fake_server, valkey
):
    server = await pinned_server(fake_server, "phub-second")
    before = await asyncio.to_thread(fake_server.sign_ins)

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as first, Viewer(valkey) as second:
        assert isinstance(await first.watch(server.id), Table)
        await eventually(lambda: asyncio.to_thread(lambda: fake_server.sign_ins() > before))
        signed_in = await asyncio.to_thread(fake_server.sign_ins)
        loops = await asyncio.to_thread(fake_server.loops)

        answer = await second.watch(server.id)

        assert isinstance(answer, Table)
        assert any(row["pid"] == 1 for row in answer.processes)
        assert list(hub.running) == [server.id]
        assert await asyncio.to_thread(fake_server.sign_ins) == signed_in == before + 1
        assert await asyncio.to_thread(fake_server.loops) == loops


async def test_the_feed_stops_after_its_last_viewer(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "phub-stop")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        await viewer.watch(server.id)
        await asyncio.sleep(FAST.close_after + 0.3)
        assert list(hub.running) == [server.id]  # watched, so it stays

        await viewer.leave(server.id)
        await eventually(lambda: not hub.running, timeout=3)
        await eventually(lambda: asyncio.to_thread(lambda: fake_server.loops() == 0), timeout=5)


async def test_an_unknown_server_is_refused_not_found(clean_auth, logs_sessions, valkey):
    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        answer = await viewer.watch(uuid4())

        assert answer == Refused(type="refused", request_id=answer.request_id, reason="not_found")
        assert hub.running == {}


async def test_a_windows_server_is_refused(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "phub-windows", os="windows")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        answer = await viewer.watch(server.id)

        assert answer == Refused(type="refused", request_id=answer.request_id, reason="not_an_ssh_server")
        assert hub.running == {}


async def test_a_feed_that_ends_before_its_table_is_refused_with_the_reason(
    clean_auth, logs_sessions, fake_server, valkey
):
    server = await pinned_server(fake_server, "phub-no-ps")

    with fake_server.hidden("/usr/bin/ps"):
        async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
            answer = await viewer.watch(server.id)

            assert answer == Refused(type="refused", request_id=answer.request_id, reason="not_available")
            await eventually(lambda: not hub.running, timeout=3)


def slow_ready(monkeypatch, slow: set[UUID], seconds: float | None) -> None:
    """Makes the feeds of these servers wait this long before they are ready (None: never)."""

    class SlowFeed(RunningFeed):
        async def ready(self) -> None:
            if self.server_id in slow:
                await (asyncio.sleep(seconds) if seconds is not None else asyncio.Event().wait())
            await super().ready()

    monkeypatch.setattr(hub_module, "RunningFeed", SlowFeed)


async def test_a_hanging_feed_does_not_delay_another_servers_table(
    clean_auth, logs_sessions, fake_server, valkey, monkeypatch
):
    hanging = await pinned_server(fake_server, "phub-hanging")
    healthy = await pinned_server(fake_server, "phub-healthy")
    slow_ready(monkeypatch, {hanging.id}, None)

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as first, Viewer(valkey) as second:
        waiting = asyncio.create_task(first.watch(hanging.id))
        await eventually(lambda: hanging.id in hub.running, timeout=5)
        try:
            async with asyncio.timeout(5):  # well under the 10 s the hanging request waits
                answer = await second.watch(healthy.id)
            assert isinstance(answer, Table)
        finally:
            waiting.cancel()
            with suppress(asyncio.CancelledError):
                await waiting


async def test_a_feed_ended_while_its_first_request_waits_is_refused(
    clean_auth, logs_sessions, fake_server, valkey, monkeypatch
):
    server = await pinned_server(fake_server, "phub-ended-waiting")
    slow_ready(monkeypatch, {server.id}, FAST.recheck_every * 3)

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        watching = asyncio.create_task(viewer.watch(server.id))
        await eventually(lambda: server.id in hub.running, timeout=5)
        async with owner_session() as session:
            await session.execute(delete(Server).where(Server.id == server.id))
            await session.commit()

        answer = await watching

        assert answer == Refused(type="refused", request_id=answer.request_id, reason="not_found")


async def test_a_removed_server_ends_its_feed_not_found(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "phub-removed")

    async with hub_running(logs_sessions, valkey) as hub, Viewer(valkey) as viewer:
        await viewer.watch(server.id)
        async with owner_session() as session:
            await session.execute(delete(Server).where(Server.id == server.id))
            await session.commit()

        await eventually(lambda: viewer.on_feed[-1:] == [Ended(type="ended", reason="not_found")], timeout=5)
        assert hub.running == {}


async def test_a_feed_shares_the_connection_of_a_log_source(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "phub-shared")
    source = JournalSource(kind="journal", server_id=server.id)
    links = Links()
    logs = Hub(logs_sessions, valkey, links=links)
    before = await asyncio.to_thread(fake_server.sign_ins)

    try:
        with fake_server.fixture("journalctl", ""):
            async with hub_running(logs_sessions, valkey, links) as hub, Viewer(valkey) as viewer:
                opened = await logs.handle(
                    OpenRequest(type="open", socket_id=uuid4().hex, request_id=uuid4().hex, source=source)
                )
                assert isinstance(opened, Opened)
                assert isinstance(await viewer.watch(server.id), Table)
                assert list(logs.running) == [source_key(source)] and list(hub.running) == [server.id]

                await eventually(lambda: asyncio.to_thread(lambda: fake_server.sign_ins() > before))
                await asyncio.sleep(0.3)
                assert await asyncio.to_thread(fake_server.sign_ins) == before + 1
    finally:
        await logs.stop()


async def test_a_listing_request_is_answered_by_the_hub_s_lister(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "phub-listing")
    request = ListingRequest(type="listing", request_id=uuid4().hex, server_id=server.id, what="units")

    async with hub_running(logs_sessions, valkey):
        pubsub = valkey.pubsub()
        try:
            await pubsub.subscribe(listing_channel(request.request_id))
            await eventually(lambda: counted(valkey, listing_channel(request.request_id)), timeout=5)
            await valkey.publish(REQUESTS, encode(request))
            async with asyncio.timeout(15):
                while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)) is None:
                    pass
        finally:
            await pubsub.aclose()

    answer = LISTING.validate_json(message["data"])
    assert isinstance(answer, UnitsListed) and answer.request_id == request.request_id
    assert "cron.service" in [unit.unit for unit in answer.units]
