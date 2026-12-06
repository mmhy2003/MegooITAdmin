"""The process hub's Lister against the fake server and a real Valkey: it checks each request again in the database,
answers on the request's listing channel with the server's units, its containers or a unit's last log lines, shares
one read between requests close together, gives each failure its reason, and stops what still runs."""

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from app.core.valkey import valkey_client
from app.inventory.models import Server
from app.logs.worker.links import Links
from app.processes.protocol import (
    LISTING,
    ContainersListed,
    ListingFailed,
    ListingRequest,
    UnitLinesRead,
    UnitLinesRequest,
    UnitsListed,
    listing_channel,
)
from app.processes.worker.lister import Lister
from auth_helpers import make_group, make_server
from collector_helpers import pinned_server
from conftest import owner_session

UNITS = ["cron.service", "nginx.service", "rsync.service", "ssh.service", "systemd-tmpfiles-clean.service"]
CONTAINERS = ["shop-web-1", "shop-db-1", "monitoring-grafana-1", "hello-adhoc"]


@pytest.fixture
async def valkey():
    client = valkey_client()
    yield client
    await client.aclose()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def listing(server_id: UUID, what: str) -> ListingRequest:
    return ListingRequest(type="listing", request_id=uuid4().hex, server_id=server_id, what=what)


def unit_lines(server_id: UUID, unit: str) -> UnitLinesRequest:
    return UnitLinesRequest(type="unit_lines", request_id=uuid4().hex, server_id=server_id, unit=unit)


async def subscribed(valkey, req: ListingRequest | UnitLinesRequest):
    """A pubsub on the request's listing channel, once Valkey confirmed the subscription."""
    pubsub = valkey.pubsub()
    await pubsub.subscribe(listing_channel(req.request_id))
    async with asyncio.timeout(5):
        while (message := await pubsub.get_message(timeout=1.0)) is None or message["type"] != "subscribe":
            pass
    return pubsub


async def published(pubsub, timeout: float = 5):
    async with asyncio.timeout(timeout):
        while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)) is None:
            pass
    return LISTING.validate_json(message["data"])


async def answered(valkey, lister: Lister, req: ListingRequest | UnitLinesRequest):
    """The lister's answer, the same as what it published on the request's channel."""
    pubsub = await subscribed(valkey, req)
    try:
        answer = await lister.answer(req)
        assert await published(pubsub) == answer
    finally:
        await pubsub.aclose()
    return answer


async def changed(server: Server, **values) -> Server:
    async with owner_session() as session:
        await session.execute(update(Server).where(Server.id == server.id).values(values))
        await session.commit()
        return (await session.execute(select(Server).where(Server.id == server.id))).scalar_one()


def show_calls(fake_server) -> int:
    return sum(line.startswith("systemctl [show]") for line in fake_server.tool_log())


async def test_units_are_listed_on_the_request_s_channel(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-units")
    req = listing(server.id, "units")

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert isinstance(answer, UnitsListed)
    assert (answer.request_id, answer.truncated) == (req.request_id, False)
    assert [unit.unit for unit in answer.units] == UNITS
    assert answer.read_at.tzinfo is not None


async def test_containers_are_listed_with_the_server_s_clock(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-containers")
    req = listing(server.id, "containers")

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert isinstance(answer, ContainersListed)
    assert answer.request_id == req.request_id
    assert answer.clock > 0
    assert [container.name for container in answer.containers] == CONTAINERS


async def test_a_unit_s_last_lines_are_read(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-lines")
    entries = [
        {"__REALTIME_TIMESTAMP": "1764237600000000", "PRIORITY": "6", "MESSAGE": "started"},
        {"__REALTIME_TIMESTAMP": "1764237601000000", "PRIORITY": "3", "MESSAGE": "broke"},
    ]
    req = unit_lines(server.id, "cron.service")

    with fake_server.fixture("journalctl", "".join(json.dumps(entry) + "\n" for entry in entries)):
        answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert isinstance(answer, UnitLinesRead)
    assert answer.request_id == req.request_id
    assert [line.text for line in answer.lines] == ["started", "broke"]


async def test_requests_close_together_share_one_read(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-cache")
    clock = Clock()
    lister = Lister(logs_sessions, valkey, Links(), clock=clock)
    fake_server.clear_tool_log()

    first = await answered(valkey, lister, listing(server.id, "units"))
    clock.now += 1.9
    second = await answered(valkey, lister, listing(server.id, "units"))
    assert [unit.unit for unit in second.units] == UNITS
    assert second.read_at == first.read_at
    assert show_calls(fake_server) == 1

    clock.now += 2.1
    third = await answered(valkey, lister, listing(server.id, "units"))
    assert show_calls(fake_server) == 2
    assert third.read_at > first.read_at


async def test_two_requests_at_once_make_one_read(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-once")
    lister = Lister(logs_sessions, valkey, Links())
    fake_server.clear_tool_log()

    first, second = await asyncio.gather(
        answered(valkey, lister, listing(server.id, "units")), answered(valkey, lister, listing(server.id, "units"))
    )

    assert [unit.unit for unit in first.units] == [unit.unit for unit in second.units] == UNITS
    assert show_calls(fake_server) == 1


async def missing(fake_server):
    return uuid4()


async def windows(fake_server):
    return (await pinned_server(fake_server, "plister-windows", os="windows")).id


async def unpinned(fake_server):
    group = await make_group("plister-unpinned-group")
    return (await make_server(group.id, "plister-unpinned", address=fake_server.host, port=fake_server.port)).id


async def flagged(fake_server):
    return (await changed(await pinned_server(fake_server, "plister-flagged"), host_key_changed_at=func.now())).id


@pytest.mark.parametrize("what", ["units", "containers", "lines"])
@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (missing, "not_found"),
        (windows, "not_an_ssh_server"),
        (unpinned, "host_key_not_pinned"),
        (flagged, "host_key_changed"),
    ],
)
async def test_a_request_the_database_refuses_fails_without_a_sign_in(
    clean_auth, logs_sessions, fake_server, valkey, make, reason, what
):
    server_id = await make(fake_server)
    before = await asyncio.to_thread(fake_server.sign_ins)
    req = unit_lines(server_id, "cron.service") if what == "lines" else listing(server_id, what)

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert answer == ListingFailed(type="listing_failed", request_id=req.request_id, reason=reason)
    assert await asyncio.to_thread(fake_server.sign_ins) == before


async def test_a_server_without_systemctl_is_not_available(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-nosystemctl")

    with fake_server.hidden("/usr/local/bin/systemctl"):
        answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), listing(server.id, "units"))

    assert isinstance(answer, ListingFailed) and answer.reason == "not_available"


async def test_a_failure_is_not_kept(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-nocache")
    lister = Lister(logs_sessions, valkey, Links())

    with fake_server.hidden("/usr/local/bin/systemctl"):
        failed = await answered(valkey, lister, listing(server.id, "units"))
    listed = await answered(valkey, lister, listing(server.id, "units"))

    assert isinstance(failed, ListingFailed)
    assert [unit.unit for unit in listed.units] == UNITS


async def test_a_sign_in_that_fails_gives_its_reason(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-refused", username="megoo-x")

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), listing(server.id, "units"))

    assert isinstance(answer, ListingFailed) and answer.reason == "key_refused"


async def test_a_listing_that_takes_too_long_times_out(clean_auth, logs_sessions, fake_server, valkey, monkeypatch):
    server = await pinned_server(fake_server, "plister-slow")
    # The last user of a connection waits for its sign-in to give up: a short one keeps the test short.
    monkeypatch.setattr("app.ssh.client.CONNECT_TIMEOUT", 2)
    lister = Lister(logs_sessions, valkey, Links(), timeout=1)

    await asyncio.to_thread(fake_server.pause)
    try:
        answer = await answered(valkey, lister, listing(server.id, "units"))
    finally:
        await asyncio.to_thread(fake_server.unpause)

    assert isinstance(answer, ListingFailed) and answer.reason == "timeout"


async def test_submit_answers_on_the_channel(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "plister-submit")
    lister = Lister(logs_sessions, valkey, Links())
    req = listing(server.id, "units")
    pubsub = await subscribed(valkey, req)
    try:
        lister.submit(req)
        answer = await published(pubsub, timeout=15)
    finally:
        await pubsub.aclose()

    assert isinstance(answer, UnitsListed) and [unit.unit for unit in answer.units] == UNITS


async def test_stop_cancels_what_still_runs(clean_auth, logs_sessions, fake_server, valkey, monkeypatch):
    server = await pinned_server(fake_server, "plister-stop")
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def forever(self, *args):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(Lister, "_read", forever)
    lister = Lister(logs_sessions, valkey, Links())
    req = listing(server.id, "units")
    pubsub = await subscribed(valkey, req)
    try:
        lister.submit(req)
        await asyncio.wait_for(started.wait(), 5)

        await asyncio.wait_for(lister.stop(), 5)

        assert cancelled.is_set()
        with pytest.raises(TimeoutError):
            await published(pubsub, timeout=0.5)
    finally:
        await pubsub.aclose()


async def test_stop_with_nothing_running_returns(logs_sessions, valkey):
    await asyncio.wait_for(Lister(logs_sessions, valkey, Links()).stop(), 1)
