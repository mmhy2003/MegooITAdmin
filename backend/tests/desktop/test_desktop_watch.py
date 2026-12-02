"""An Owner watches a live desktop over WS /api/ws/desktop/watch: a read-only join of its guacd connection, which gets
drawing only, audited, at most five at once, and ended by the session's end. Nothing a watcher sends reaches guacd
but flow control."""

import asyncio
import contextlib
import json
import uuid
from dataclasses import dataclass

import pytest
from auth_helpers import add_grant, events, make_group, signed_in
from collector_helpers import eventually
from desktop_helpers import desktop_server, frames_until, next_text, open_desktop, recording_dump
from remote_helpers import open_terminal, session_rows, set_policy, terminal_server
from socket_helpers import close_code, connect, serving
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from app.auth.models import User
from app.auth.sessions import COOKIE
from app.desktop import guac
from app.desktop.guac import Parser, encode
from app.main import create_app
from app.remote import live
from app.remote.policy import SessionPolicy

DESKTOP = "/api/ws/desktop"
PATH = "/api/ws/desktop/watch"
ROUTE = "WS /api/ws/desktop/watch"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
DRAWING = {"img", "rect", "cfill", "copy", "size", "png", "cursor"}
# What a watcher may try: a key, the pointer at a place guacd never reports, a clipboard stream, a file stream.
WATCHER_TRIES = [
    encode("key", "113", "1"), encode("key", "113", "0"),
    encode("mouse", "777", "555", "1"),
    encode("clipboard", "0", "text/plain"), encode("blob", "0", "d2F0Y2g="), encode("end", "0"),
    encode("file", "1", "text/plain", "watch.txt"), encode("blob", "1", "d2F0Y2g="), encode("end", "1"),
    encode("size", "640", "480"), encode("disconnect"),
]


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def keep_alive(ws) -> None:
    """Sends a nop every few seconds, as guacamole-common-js does, or guacd drops the user."""
    with contextlib.suppress(ConnectionClosed):
        while True:
            await asyncio.sleep(4)
            await ws.send(encode("nop"))


@contextlib.asynccontextmanager
async def kept_alive(ws):
    task = asyncio.create_task(keep_alive(ws))
    try:
        yield ws
    finally:
        task.cancel()


@dataclass
class Person:
    """An Operator's open desktop, and the Owner's signed-in browser. The desktop's socket is read as a browser
    does: its syncs are answered and its text messages go to `texts`. A socket nobody reads holds guacd back, and a
    watcher then never gets the screen."""

    user: User
    session_id: uuid.UUID
    ws: ClientConnection
    owner: User
    owner_cookie: str
    texts: asyncio.Queue


@contextlib.asynccontextmanager
async def a_desktop(api, clock, socket_base, fake_desktop, protocol: str = "rdp", clipboard: bool = False):
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_clipboard=clipboard))
    async with (
        signed_in(api, clock, OWNER, "owner") as (owner, owner_browser),
        signed_in(api, clock, OPERATOR) as (user, browser),
    ):
        server, account_id = await desktop_server(owner_browser, fake_desktop, group.id, protocol)
        await add_grant(user.id, group.id, "operator", connect_rdp=True)
        async with connect(socket_base, DESKTOP, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened"
            await frames_until(ws, "sync")
            texts: asyncio.Queue = asyncio.Queue()
            reader = asyncio.create_task(read_frames(ws, None, texts))
            try:
                async with kept_alive(ws):
                    yield Person(user, uuid.UUID(opened["session_id"]), ws, owner, owner_browser.cookies.get(COOKIE),
                                 texts)
            finally:
                reader.cancel()


@pytest.fixture
async def person(api, clock, socket_base, fake_desktop):
    async with a_desktop(api, clock, socket_base, fake_desktop) as opened:
        yield opened


@pytest.fixture
def join_writes(monkeypatch) -> list[bytes]:
    """Every write to a watcher's guacd connection after its handshake."""
    writes: list[bytes] = []
    join_connection = guac.join_connection

    async def spied(*args, **kwargs):
        conn = await join_connection(*args, **kwargs)
        write = conn.write

        async def recorded(raw: bytes) -> None:
            writes.append(raw)
            await write(raw)

        conn.write = recorded
        return conn

    monkeypatch.setattr(guac, "join_connection", spied)
    return writes


async def watch(ws, session_id) -> dict:
    await ws.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
    return await next_text(ws, timeout=15)


async def assert_refused(ws, detail: str) -> None:
    assert await next_text(ws) == {"type": "refused", "detail": detail}
    assert await close_code(ws) == 1000


async def watchers_count(person: Person) -> int:
    """The person's next watchers message."""
    while (message := await asyncio.wait_for(person.texts.get(), 15))["type"] != "watchers":
        pass
    return message["count"]


async def read_frames(ws, seen: list[guac.Instruction] | None, texts: asyncio.Queue | None = None) -> None:
    """Adds the instructions of the socket's binary frames to `seen` until it closes, answering guacd's syncs as a live
    browser does. Text messages go to `texts`, or are skipped."""
    parser = Parser()
    with contextlib.suppress(ConnectionClosed):
        while True:
            message = await ws.recv()
            if not isinstance(message, bytes):
                if texts is not None:
                    texts.put_nowait(json.loads(message))
                continue
            for instruction, _ in parser.feed(message):
                if seen is not None:
                    seen.append(instruction)
                if instruction.opcode == "sync":
                    await ws.send(encode("sync", instruction.args[0]))


async def test_no_cookie_closes_4401(socket_base):
    async with connect(socket_base, PATH) as ws:
        assert await close_code(ws) == 4401


async def test_an_owner_watches_the_drawing_and_the_person_is_told(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws, kept_alive(ws):
        assert await watch(ws, person.session_id) == {"type": "watching", "protocol": "rdp"}
        assert await watchers_count(person) == 1
        seen = await frames_until(ws, "sync")
        assert DRAWING & {instruction.opcode for instruction in seen}
    assert await watchers_count(person) == 0
    assert live.get(person.session_id).watchers == set()

    (watched,) = await events("remote_session.watched")
    assert watched.actor_id == str(person.owner.id)
    assert watched.result_detail["user_id"] == str(person.user.id)
    assert watched.result_detail["protocol"] == "rdp"
    assert watched.context["remote_session"] == str(person.session_id)


async def test_the_sixth_watcher_is_refused(socket_base, person):
    watchers = [connect(socket_base, PATH, person.owner_cookie) for _ in range(live.MAX_WATCHERS)]
    opened = [await w.__aenter__() for w in watchers]
    try:
        for ws in opened:
            assert (await watch(ws, person.session_id))["type"] == "watching"
        async with connect(socket_base, PATH, person.owner_cookie) as sixth:
            await sixth.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
            await assert_refused(sixth, "too_many_watchers")
    finally:
        for w in watchers:
            await w.__aexit__(None, None, None)
    assert len(await events("remote_session.watched")) == live.MAX_WATCHERS


async def test_an_auditor_is_refused_and_recorded(api, clock, socket_base, person, join_writes):
    async with signed_in(api, clock, "auditor@example.com", "auditor") as (auditor, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
            await assert_refused(ws, "forbidden")
    (denied,) = await events("access.denied")
    assert (denied.actor_id, denied.result_detail, denied.target_type, denied.target_id) == (
        str(auditor.id), {"required": "owner", "route": ROUTE}, "remote_session", str(person.session_id)
    )
    assert await events("remote_session.watched") == []
    assert live.get(person.session_id).watchers == set()
    assert join_writes == []


async def test_an_unknown_session_is_not_found(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        await ws.send(json.dumps({"type": "watch", "session_id": str(uuid.uuid4())}))
        await assert_refused(ws, "not_found")


@pytest.mark.parametrize("message", ["not json", json.dumps({"type": "watch"}), b"\x00binary"])
async def test_an_invalid_first_message_is_refused(socket_base, person, message):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        await ws.send(message)
        await assert_refused(ws, "invalid_message")


async def test_nothing_a_watcher_sends_reaches_guacd_but_flow_control(socket_base, person, join_writes):
    async with connect(socket_base, PATH, person.owner_cookie) as ws, kept_alive(ws):
        assert (await watch(ws, person.session_id))["type"] == "watching"
        await frames_until(ws, "sync")
        for raw in WATCHER_TRIES:
            await ws.send(raw)
        await ws.send(encode("sync", "1"))
        await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
        await ws.send(encode("nop"))

        # The watcher's own sync comes after every try, and the keep-alive sends nops: once the sync is in, so is
        # whatever of the tries reached guacd.
        async def got_the_sync() -> bool:
            return encode("sync", "1") in join_writes

        await eventually(got_the_sync, timeout=10)
    parser = Parser()
    written = [instruction.opcode for raw in join_writes for instruction, _ in parser.feed(raw)]
    assert set(written) <= {"sync", "ack", "nop"} and "nop" in written

    await person.ws.close()

    async def closed() -> bool:
        return (await session_rows())[0].ended_at is not None

    await eventually(closed, timeout=15)
    dump = await recording_dump(person.session_id)
    assert b"3.key," not in dump and encode("mouse", "777", "555", "1") not in dump


async def test_the_end_of_the_session_ends_the_watch_with_its_reason(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws, kept_alive(ws):
        assert (await watch(ws, person.session_id))["type"] == "watching"
        await frames_until(ws, "sync")
        await person.ws.close()
        while isinstance(message := await asyncio.wait_for(ws.recv(), 15), bytes):
            pass
        assert json.loads(message) == {"type": "ended", "reason": "disconnected"}
        assert await close_code(ws) == 1000


async def test_a_terminal_is_not_a_desktop(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        cookie = browser.cookies.get(COOKIE)
        async with connect(socket_base, "/api/ws/terminal", cookie) as terminal:
            assert await open_terminal(terminal, server.id) == {"type": "accepted"}
            opened = await next_text(terminal)
            async with connect(socket_base, PATH, cookie) as ws:
                await ws.send(json.dumps({"type": "watch", "session_id": opened["session_id"]}))
                await assert_refused(ws, "not_a_desktop")
            assert live.get(uuid.UUID(opened["session_id"])).watchers == set()
    assert await events("remote_session.watched") == []


async def test_the_terminal_watch_refuses_a_desktop(socket_base, person):
    async with connect(socket_base, "/api/ws/terminal/watch", person.owner_cookie) as ws:
        await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
        await assert_refused(ws, "not_a_terminal")


async def test_a_watcher_never_gets_the_clipboard(api, clock, socket_base, fake_desktop):
    """Over VNC, as the fake desktop syncs the X clipboard there: the person gets the canary, the watcher no
    clipboard instruction at all."""
    canary = f"canary-watch-{uuid.uuid4().hex[:8]}"
    fake_desktop.set_clipboard("before the watch")
    async with a_desktop(api, clock, socket_base, fake_desktop, "vnc", clipboard=True) as opened:
        async with connect(socket_base, PATH, opened.owner_cookie) as ws, kept_alive(ws):
            assert (await watch(ws, opened.session_id))["type"] == "watching"
            seen: list[guac.Instruction] = []
            reader = asyncio.create_task(read_frames(ws, seen))
            try:
                fake_desktop.set_clipboard(canary)

                async def told() -> bool:
                    return any(event.result_detail["direction"] == "to_browser"
                               and event.result_detail["size"] == len(canary)
                               for event in await events("remote_session.clipboard"))

                await eventually(told, timeout=45)
                await asyncio.sleep(2)
            finally:
                reader.cancel()
    assert seen and "clipboard" not in {instruction.opcode for instruction in seen}
    assert canary not in json.dumps([instruction.args for instruction in seen])
