"""One server's process feed against the fake server and a real Valkey: the table of its first sample, labelled and
locked, its changes on the feed's channel every 2 seconds, the group's names it takes on a refresh, how it ends, and
nothing left on the server when it stops."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from uuid import uuid4

import pytest

from app.core.valkey import valkey_client
from app.inventory.models import Server
from app.logs.worker.links import Links
from app.processes import parse
from app.processes.protocol import ON_FEED, Changes, Ended, feed_channel
from app.processes.worker.feed import RunningFeed
from app.ssh import client
from collector_helpers import eventually, pinned_server
from processes_helpers import end_session, platform_session


@pytest.fixture
async def valkey():
    client = valkey_client()
    yield client
    await client.aclose()


@asynccontextmanager
async def watching(valkey, server: Server) -> AsyncIterator[list]:
    """The messages published on the server's feed channel, collected while inside."""
    pubsub = valkey.pubsub()
    await pubsub.subscribe(feed_channel(server.id))
    async with asyncio.timeout(5):
        while (await pubsub.get_message(timeout=1.0) or {}).get("type") != "subscribe":
            pass
    messages: list = []

    async def collect() -> None:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message is not None:
                messages.append(ON_FEED.validate_json(message["data"]))

    task = asyncio.create_task(collect())
    try:
        yield messages
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await pubsub.aclose()


@asynccontextmanager
async def running(server: Server, valkey, names: frozenset[str] = frozenset()) -> AsyncIterator[tuple]:
    """The feed running while inside, past its first sample, and the feeds passed to on_end; leaving stops it."""
    feed = RunningFeed(server, links=Links(), valkey=valkey, names=names, containers={})
    ended: list = []
    feed.start(ended.append)
    try:
        async with asyncio.timeout(15):
            await feed.ready()
        yield feed, ended
    finally:
        await feed.stop()


def sleeper(fake_server) -> int:
    """Starts a `sleep 30` of its own session on the fake server and gives its PID."""
    started = fake_server.exec("sh", "-c", "setsid sleep 30 >/dev/null 2>&1 & echo $!")
    return int(started.stdout.strip())


def row_of(feed: RunningFeed, pid: int) -> dict:
    return next(row for row in feed.table().processes if row["pid"] == pid)


async def test_the_first_table_holds_sshd_protected_as_pid_1(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-first")

    async with running(server, valkey) as (feed, ended):
        table = feed.table()
        sshd = row_of(feed, 1)

    assert feed.server_id == server.id
    assert (sshd["name"], sshd["user"], sshd["protected"]) == ("sshd", "root", "pid_1")
    assert sshd["cpu"] is None
    assert table.memory_total > 0
    assert (table.hidden, table.truncated) == (False, False)
    assert ended == []


async def test_megoos_own_processes_are_locked_as_platform(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-platform")

    async with running(server, valkey) as (feed, _):
        loop = [row for row in feed.table().processes if row["cmdline"] == "sh -s 2"]

    assert loop  # the loop, and the subshell of its pipeline while a sample runs
    assert {(row["user"], row["protected"]) for row in loop} == {("megoo", "platform")}


async def test_a_platform_sessions_root_processes_are_locked_as_platform(
    clean_auth, logs_sessions, fake_server, valkey
):
    server = await pinned_server(fake_server, "feed-session")
    shell, root = platform_session(fake_server)
    pid = sleeper(fake_server)
    try:
        async with running(server, valkey) as (feed, _):
            locks = {each: row_of(feed, each)["protected"] for each in root}
            other = row_of(feed, pid)["protected"]
    finally:
        end_session(fake_server, shell, root)
        fake_server.exec("kill", "-KILL", str(pid))

    assert locks == dict.fromkeys(root, "platform")
    assert other is None


async def test_changes_are_published_on_the_feed_channel_every_2_seconds(
    clean_auth, logs_sessions, fake_server, valkey
):
    server = await pinned_server(fake_server, "feed-changes")
    pid = None
    try:
        async with watching(valkey, server) as messages, running(server, valkey) as (feed, _):
            pid = sleeper(fake_server)

            def seen() -> bool:
                return any(
                    row["pid"] == pid and row["cmdline"] == "sleep 30"
                    for message in messages if isinstance(message, Changes) for row in message.changed
                )

            await eventually(seen)
            await eventually(lambda: len(messages) >= 2)
    finally:
        if pid is not None:
            fake_server.exec("kill", "-KILL", str(pid))

    assert all(isinstance(message, Changes) for message in messages)
    first, second = messages[0], messages[1]
    assert 1.0 <= (second.time - first.time).total_seconds() <= 4.0


async def test_a_group_name_locks_on_refresh(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-refresh")
    pid = sleeper(fake_server)
    try:
        async with watching(valkey, server) as messages, running(server, valkey) as (feed, _):
            assert row_of(feed, pid)["protected"] is None

            feed.refresh(frozenset({"sleep"}), {})

            def locked() -> bool:
                return any(
                    row["pid"] == pid and row.get("protected") == "group"
                    for message in messages if isinstance(message, Changes) for row in message.changed
                )

            await eventually(locked)
            assert row_of(feed, pid)["protected"] == "group"
    finally:
        fake_server.exec("kill", "-KILL", str(pid))


async def test_without_ps_the_feed_ends_not_available(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-nops")

    with fake_server.hidden("/usr/bin/ps"):
        async with watching(valkey, server) as messages, running(server, valkey) as (feed, ended):
            await eventually(lambda: ended and messages)

    assert ended == [feed]
    assert messages == [Ended(type="ended", reason="not_available")]


async def test_output_that_ends_by_itself_ends_the_feed_failed(
    clean_auth, logs_sessions, fake_server, valkey, monkeypatch
):
    server = await pinned_server(fake_server, "feed-exits")
    monkeypatch.setattr(parse, "FEED_SCRIPT", b"exit 0\n")

    async with watching(valkey, server) as messages, running(server, valkey) as (feed, ended):
        await eventually(lambda: ended and messages)

    assert messages == [Ended(type="ended", reason="failed")]


async def test_three_broken_samples_end_the_feed_failed(clean_auth, logs_sessions, fake_server, valkey, monkeypatch):
    server = await pinned_server(fake_server, "feed-broken")
    script = b"while :; do printf '#H\\tbad\\n#E\\t0\\n' || exit 0; sleep 0.2 || exit 0; done\n"
    monkeypatch.setattr(parse, "FEED_SCRIPT", script)

    async with watching(valkey, server) as messages, running(server, valkey) as (feed, ended):
        await eventually(lambda: ended and messages)

    assert messages == [Ended(type="ended", reason="failed")]


async def test_a_refused_key_ends_the_feed_key_refused(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-refused", username="nobody")

    async with watching(valkey, server) as messages, running(server, valkey) as (feed, ended):
        await eventually(lambda: ended and messages)

    assert messages == [Ended(type="ended", reason="key_refused")]


async def test_stop_leaves_no_loop_on_the_server(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-stop")

    async with watching(valkey, server) as messages:
        async with running(server, valkey) as (_, ended):
            assert fake_server.loops() >= 1
        await eventually(lambda: fake_server.loops() == 0)

    assert ended == []
    assert not any(isinstance(message, Ended) for message in messages)


async def test_a_caller_cancelled_while_stop_waits_stays_cancelled():
    server = Server(id=uuid4(), connection_settings={"username": "megoo"})
    feed = RunningFeed(server, links=Links(), valkey=None, names=frozenset(), containers={})

    async def slow_to_close() -> None:  # a feed whose channel takes a while to close, as during a sign-in
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.5)

    feed._task = asyncio.create_task(slow_to_close())
    await asyncio.sleep(0)
    caller = asyncio.create_task(feed.stop())
    await asyncio.sleep(0.1)
    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
    await asyncio.gather(feed._task, return_exceptions=True)


async def test_end_publishes_one_ended_and_leaves_no_loop(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-end")

    async with watching(valkey, server) as messages:
        async with running(server, valkey) as (feed, ended):
            await feed.end("not_found")
            await eventually(lambda: messages)
        await eventually(lambda: fake_server.loops() == 0)

    assert messages == [Ended(type="ended", reason="not_found")]
    assert ended == []


async def test_ctl_is_2_on_the_fake_server(clean_auth, logs_sessions, fake_server, valkey):
    server = await pinned_server(fake_server, "feed-ctl")

    async with running(server, valkey) as (feed, _):
        assert feed.table().ctl == 2


async def test_a_failed_megoo_ctl_check_gives_no_ctl_and_the_table_still(
    clean_auth, logs_sessions, fake_server, valkey, monkeypatch
):
    server = await pinned_server(fake_server, "feed-noctl")

    async def failing(conn):
        raise client.AccountCheckFailed()

    monkeypatch.setattr(client, "setup_of", failing)

    async with running(server, valkey) as (feed, ended):
        table = feed.table()

    assert table.ctl is None
    assert row_of(feed, 1)["protected"] == "pid_1"
    assert ended == []
