"""The logs worker's Lister against the fake server and a real Valkey: it checks each list request again in the
database, answers on the request's listing channel, lists the files of the database's patterns, shares one listing
between requests at once, keeps a good one for a while, gives each failure its reason, and stops what still runs."""

import asyncio
import secrets
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from app.core.valkey import valkey_client
from app.inventory.models import Server
from app.logs.listing import ListedUnit
from app.logs.protocol import LISTING, ListFailed, Listed, ListRequest, listing_channel
from app.logs.worker.links import Links
from app.logs.worker.lister import Lister
from auth_helpers import make_group, make_server
from collector_helpers import pinned_server
from conftest import owner_session
from logs_helpers import add_pattern

SERVICES = ["cron.service", "nginx.service", "ssh.service", "systemd-tmpfiles-clean.service"]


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


def request(server_id: UUID, what: str) -> ListRequest:
    return ListRequest(type="list", request_id=uuid4().hex, server_id=server_id, what=what)


async def subscribed(valkey, req: ListRequest):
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


async def answered(valkey, lister: Lister, req: ListRequest) -> Listed | ListFailed:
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


def systemctl_calls(fake_server) -> int:
    return sum(line.startswith("systemctl ") for line in fake_server.tool_log())


def log_dir() -> str:
    return f"/var/log/megoo-tests/lister-{secrets.token_hex(4)}"


async def test_units_lists_the_services(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-units")
    req = request(server.id, "units")

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert isinstance(answer, Listed)
    assert (answer.request_id, answer.what, answer.files, answer.truncated) == (req.request_id, "units", [], False)
    assert [unit.unit for unit in answer.units] == SERVICES
    assert all(isinstance(unit, ListedUnit) for unit in answer.units)


async def missing(fake_server):
    return uuid4()


async def windows(fake_server):
    return (await pinned_server(fake_server, "lister-windows", os="windows")).id


async def unpinned(fake_server):
    group = await make_group("lister-unpinned-group")
    return (await make_server(group.id, "lister-unpinned", address=fake_server.host, port=fake_server.port)).id


async def flagged(fake_server):
    return (await changed(await pinned_server(fake_server, "lister-flagged"), host_key_changed_at=func.now())).id


@pytest.mark.parametrize("what", ["units", "files"])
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
    req = request(server_id, what)

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert answer == ListFailed(type="list_failed", request_id=req.request_id, reason=reason)
    assert await asyncio.to_thread(fake_server.sign_ins) == before


async def test_files_use_the_patterns_of_the_database(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-files")
    d = log_dir()
    fake_server.append(f"{d}/a.log", "")
    fake_server.append(f"{d}/b.log", "")
    await add_pattern(server.server_group_id, f"{d}/*.log")

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), request(server.id, "files"))

    assert isinstance(answer, Listed)
    assert (answer.what, answer.files, answer.units, answer.truncated) == ("files", [f"{d}/a.log", f"{d}/b.log"],
                                                                           [], False)


async def test_a_group_without_patterns_lists_no_file_and_signs_in_nowhere(
    clean_auth, logs_sessions, fake_server, valkey
):
    server = await pinned_server(fake_server, "lister-nopatterns")
    before = await asyncio.to_thread(fake_server.sign_ins)
    req = request(server.id, "files")

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), req)

    assert answer == Listed(type="listed", request_id=req.request_id, what="files", files=[])
    assert await asyncio.to_thread(fake_server.sign_ins) == before


async def test_two_requests_at_once_make_one_listing(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-once")
    lister = Lister(logs_sessions, valkey, Links())
    fake_server.clear_tool_log()

    first, second = await asyncio.gather(
        answered(valkey, lister, request(server.id, "units")), answered(valkey, lister, request(server.id, "units"))
    )

    assert [unit.unit for unit in first.units] == [unit.unit for unit in second.units] == SERVICES
    assert systemctl_calls(fake_server) == 1


async def test_a_good_listing_is_kept_for_a_while(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-cache")
    clock = Clock()
    lister = Lister(logs_sessions, valkey, Links(), cache_for=15, clock=clock)
    fake_server.clear_tool_log()

    await answered(valkey, lister, request(server.id, "units"))
    clock.now += 14
    second = await answered(valkey, lister, request(server.id, "units"))
    assert [unit.unit for unit in second.units] == SERVICES
    assert systemctl_calls(fake_server) == 1

    clock.now += 2
    await answered(valkey, lister, request(server.id, "units"))
    assert systemctl_calls(fake_server) == 2


async def test_a_changed_pattern_set_lists_the_files_again(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-repattern")
    first, second = log_dir(), log_dir()
    fake_server.append(f"{first}/a.log", "")
    fake_server.append(f"{second}/b.log", "")
    lister = Lister(logs_sessions, valkey, Links())
    await add_pattern(server.server_group_id, f"{first}/*.log")

    before = await answered(valkey, lister, request(server.id, "files"))
    await add_pattern(server.server_group_id, f"{second}/*.log")
    after = await answered(valkey, lister, request(server.id, "files"))

    assert before.files == [f"{first}/a.log"]
    assert after.files == sorted([f"{first}/a.log", f"{second}/b.log"])


async def test_a_server_without_systemctl_is_not_available(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-nosystemctl")

    with fake_server.hidden("/usr/local/bin/systemctl"):
        answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), request(server.id, "units"))

    assert isinstance(answer, ListFailed) and answer.reason == "not_available"


async def test_a_command_that_fails_fails(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-exit")

    with fake_server.fixture("systemctl_list-units", "", exit=1):
        answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), request(server.id, "units"))

    assert isinstance(answer, ListFailed) and answer.reason == "failed"


async def unreachable(fake_server):
    group = await make_group("lister-unreachable-group")
    server = await make_server(group.id, "lister-unreachable", address=fake_server.host, port=1)
    return await changed(server, host_key=fake_server.host_key(), host_key_pinned_at=func.now(),
                         connection_settings={"username": "megoo"})


async def refused(fake_server):
    return await pinned_server(fake_server, "lister-refused", username="megoo-x")


@pytest.mark.parametrize(("make", "reason"), [(unreachable, "unreachable"), (refused, "key_refused")])
async def test_a_sign_in_that_fails_gives_its_reason(clean_auth, logs_sessions, fake_server, valkey, make, reason):
    server = await make(fake_server)

    answer = await answered(valkey, Lister(logs_sessions, valkey, Links()), request(server.id, "units"))

    assert isinstance(answer, ListFailed) and answer.reason == reason


async def test_a_listing_that_takes_too_long_times_out(clean_auth, logs_sessions, fake_server, valkey, monkeypatch):
    server = await pinned_server(fake_server, "lister-slow")
    # The last user of a connection waits for its sign-in to give up: a short one keeps the test short.
    monkeypatch.setattr("app.ssh.client.CONNECT_TIMEOUT", 2)
    lister = Lister(logs_sessions, valkey, Links(), timeout=1)

    await asyncio.to_thread(fake_server.pause)
    try:
        answer = await answered(valkey, lister, request(server.id, "units"))
    finally:
        await asyncio.to_thread(fake_server.unpause)

    assert isinstance(answer, ListFailed) and answer.reason == "timeout"


async def test_a_failure_is_not_kept(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-nocache")
    lister = Lister(logs_sessions, valkey, Links())

    with fake_server.fixture("systemctl_list-units", "", exit=1):
        failed = await answered(valkey, lister, request(server.id, "units"))
    listed = await answered(valkey, lister, request(server.id, "units"))

    assert isinstance(failed, ListFailed)
    assert [unit.unit for unit in listed.units] == SERVICES


async def test_submit_answers_on_the_channel(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "lister-submit")
    lister = Lister(logs_sessions, valkey, Links())
    req = request(server.id, "units")
    pubsub = await subscribed(valkey, req)
    try:
        lister.submit(req)
        answer = await published(pubsub, timeout=15)
    finally:
        await pubsub.aclose()

    assert isinstance(answer, Listed) and [unit.unit for unit in answer.units] == SERVICES


async def test_stop_cancels_what_still_runs(clean_auth, logs_sessions, fake_server, valkey, monkeypatch):
    server = await pinned_server(fake_server, "lister-stop")
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def forever(self, *args):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(Lister, "_list", forever)
    lister = Lister(logs_sessions, valkey, Links())
    req = request(server.id, "units")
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
