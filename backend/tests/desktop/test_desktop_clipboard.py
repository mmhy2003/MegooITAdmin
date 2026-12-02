"""The group's clipboard switch, over VNC on the fake desktop, which syncs the X clipboard. Off, guacd is told to
disable copy and paste and no clipboard stream passes either way. On, each stream is held until it ends, its use is
recorded as remote_session.clipboard with its direction and size, then it is forwarded whole. The content is in no
audit row and no recording piece; a stream over 256 KiB is dropped, and a use that cannot be recorded ends the
session before anything is forwarded."""

import asyncio
import base64
import contextlib
import json
import time
import uuid
from contextlib import asynccontextmanager

import pytest
from auth_helpers import audit_rows, events, make_group, signed_in
from collector_helpers import eventually
from desktop_helpers import desktop_server, frames_until, next_text, open_desktop, recording_dump
from remote_helpers import session_rows, set_policy
from socket_helpers import close_code, connect, serving
from websockets.exceptions import ConnectionClosed

from app.audit import writer
from app.auth.sessions import COOKIE
from app.desktop import guac
from app.desktop.filter import CLIPBOARD_MAX
from app.desktop.guac import Parser, encode
from app.main import create_app
from app.remote import live
from app.remote.policy import SessionPolicy

PATH = "/api/ws/desktop"
OWNER = "owner@example.com"
BEFORE = "on the desktop before"
# x11vnc sends the X clipboard about 15 s after a VNC connection opens, an empty one first, then each change within
# about 2 s.
FIRST_CLIPBOARD = 40


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
def from_server() -> str:
    """A canary for the desktop's clipboard, new for each test: x11vnc does not send a text it sent before."""
    return f"canary-from-server-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def to_server() -> str:
    return f"canary-to-server-{uuid.uuid4().hex[:8]}"


@pytest.fixture
def guacd_params(monkeypatch) -> list[dict[str, str]]:
    """The parameters of every connection the backend opens through guacd."""
    seen: list[dict[str, str]] = []
    open_connection = guac.open_connection

    async def spied(protocol, params, size, **kwargs):
        seen.append(dict(params))
        return await open_connection(protocol, params, size, **kwargs)

    monkeypatch.setattr(guac, "open_connection", spied)
    return seen


@asynccontextmanager
async def a_desktop(api, clock, socket_base, fake_desktop, *, clipboard: bool):
    """The Owner in an open VNC desktop of a group whose clipboard switch is `clipboard`: (ws, session_id). The X
    clipboard holds BEFORE when it opens. The browser sends a nop every few seconds, as guacamole-common-js does, or
    guacd drops it."""
    fake_desktop.set_clipboard(BEFORE)
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(desktop_clipboard=clipboard))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened["type"] == "opened" and opened["clipboard"] is clipboard
            await frames_until(ws, "sync")
            alive = asyncio.create_task(keep_alive(ws))
            try:
                yield ws, uuid.UUID(opened["session_id"])
            finally:
                alive.cancel()


async def keep_alive(ws) -> None:
    with contextlib.suppress(ConnectionClosed):
        while True:
            await asyncio.sleep(4)
            await ws.send(encode("nop"))


def clipboard_stream(text: str | bytes, index: str = "0", blob: int = 6048) -> list[bytes]:
    """A clipboard stream as the browser sends it, one instruction a frame: the opener, the blobs, the end."""
    data = text.encode() if isinstance(text, str) else text
    blobs = [encode("blob", index, base64.b64encode(data[at:at + blob]).decode()) for at in range(0, len(data), blob)]
    return [encode("clipboard", index, "text/plain"), *blobs, encode("end", index)]


async def send_clipboard(ws, text: str | bytes, blob: int = 6048) -> None:
    for frame in clipboard_stream(text, blob=blob):
        await ws.send(frame)


async def clipboards_until(ws, text: str | None, timeout: float) -> list[str]:
    """The text of each clipboard stream the socket sends, up to the one that holds `text`, answering guacd's syncs as
    a live browser does. Raises TimeoutError when that stream does not come within `timeout` seconds."""
    parser, received = Parser(), []
    streams: dict[str, bytearray] = {}
    async with asyncio.timeout(timeout):
        while True:
            message = await ws.recv()
            if not isinstance(message, bytes):
                continue
            for instruction, _ in parser.feed(message):
                opcode, args = instruction.opcode, instruction.args
                if opcode == "sync":
                    await ws.send(encode("sync", args[0]))
                elif opcode == "clipboard":
                    streams[args[0]] = bytearray()
                elif opcode == "blob" and args[0] in streams:
                    streams[args[0]] += base64.b64decode(args[1])
                elif opcode == "end" and args[0] in streams:
                    received.append(streams.pop(args[0]).decode())
                    if received[-1] == text:
                        return received


async def no_clipboard_for(ws, seconds: float) -> None:
    with pytest.raises(TimeoutError):
        await clipboards_until(ws, None, seconds)


async def x_clipboard_is(fake_desktop, text: str) -> None:
    async def same() -> bool:
        return fake_desktop.clipboard() == text

    await eventually(same, timeout=15)


async def closed_row():
    async def closed() -> bool:
        rows = await session_rows()
        return len(rows) == 1 and rows[0].ended_at is not None

    await eventually(closed, timeout=15)
    (row,) = await session_rows()
    return row


def without(rows: list[str] | bytes, *canaries: str) -> None:
    """None of the canaries is in the rows, in clear or as the base64 of a blob."""
    text = rows.decode(errors="replace") if isinstance(rows, bytes) else "\n".join(rows)
    for canary in canaries:
        assert canary not in text
        assert base64.b64encode(canary.encode()).decode() not in text


async def clipboard_events(direction: str | None = None):
    found = await events("remote_session.clipboard")
    return [event for event in found if direction is None or event.result_detail["direction"] == direction]


async def test_off_guacd_disables_copy_and_paste_and_nothing_passes(api, clock, socket_base, fake_desktop,
                                                                     guacd_params, from_server, to_server):
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=False) as (ws, _):
        (params,) = guacd_params
        assert params["disable-copy"] == "true" and params["disable-paste"] == "true"
        fake_desktop.set_clipboard(from_server)
        await no_clipboard_for(ws, 25)
        await send_clipboard(ws, to_server)
        await asyncio.sleep(2)
        assert fake_desktop.clipboard() == from_server
    assert await clipboard_events() == []


async def test_on_the_browser_gets_the_desktops_clipboard_and_one_event(api, clock, socket_base, fake_desktop,
                                                                         guacd_params, from_server):
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=True) as (ws, _):
        (params,) = guacd_params
        assert "disable-copy" not in params and "disable-paste" not in params
        fake_desktop.set_clipboard(from_server)
        received = await clipboards_until(ws, from_server, FIRST_CLIPBOARD)
    # One event a stream: x11vnc's empty clipboard before it is a use too.
    used = await clipboard_events("to_browser")
    assert [event.result_detail["size"] for event in used] == [len(text) for text in received]
    last = used[-1]
    assert last.result == "success"
    assert last.result_detail["size"] == len(from_server)
    assert last.result_detail["mimetype"] == "text/plain"
    without(await audit_rows(), from_server)


async def test_on_the_browsers_clipboard_reaches_the_desktop_with_one_event(api, clock, socket_base, fake_desktop,
                                                                            to_server):
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=True) as (ws, _):
        await send_clipboard(ws, to_server)
        await x_clipboard_is(fake_desktop, to_server)
    (used,) = await clipboard_events("to_server")
    assert used.result == "success"
    assert used.result_detail == used.result_detail | {"size": len(to_server), "mimetype": "text/plain"}
    without(await audit_rows(), to_server)


async def test_no_clipboard_is_in_the_recording(api, clock, socket_base, fake_desktop, from_server, to_server):
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=True) as (ws, session_id):
        fake_desktop.set_clipboard(from_server)
        await clipboards_until(ws, from_server, FIRST_CLIPBOARD)
        await send_clipboard(ws, to_server)
        await x_clipboard_is(fake_desktop, to_server)
    await closed_row()
    without(await recording_dump(session_id), from_server, to_server)


async def test_a_clipboard_from_the_browser_is_activity(api, clock, socket_base, fake_desktop, to_server):
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=True) as (ws, session_id):
        live.get(session_id).last_active = time.monotonic() - 60
        await send_clipboard(ws, to_server)
        await x_clipboard_is(fake_desktop, to_server)
        assert time.monotonic() - live.get(session_id).last_active < 30


async def test_a_clipboard_over_256_kib_is_dropped_with_a_failure_event(api, clock, socket_base, fake_desktop,
                                                                       to_server):
    big = b"x" * (300 * 1024)
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=True) as (ws, _):
        await send_clipboard(ws, big, blob=30 * 1024)
        # The session goes on: a later clipboard passes.
        await send_clipboard(ws, to_server)
        await x_clipboard_is(fake_desktop, to_server)
    failed, passed = await clipboard_events("to_server")
    assert failed.result == "failure"
    assert failed.result_detail["reason"] == "too_large"
    assert failed.result_detail["size"] > CLIPBOARD_MAX
    assert passed.result == "success"


async def test_a_use_that_cannot_be_recorded_is_not_forwarded_and_closes_1011(api, clock, socket_base,
                                                                               fake_desktop, monkeypatch, to_server):
    record_alone = writer.record_alone

    async def fails_for_clipboard(event):
        if event.action == "remote_session.clipboard":
            raise RuntimeError("the audit log is down")
        return await record_alone(event)

    monkeypatch.setattr("app.remote.terminal.record_alone", fails_for_clipboard)
    async with a_desktop(api, clock, socket_base, fake_desktop, clipboard=True) as (ws, _):
        with contextlib.suppress(ConnectionClosed):
            await send_clipboard(ws, to_server)
        ended = None
        with contextlib.suppress(ConnectionClosed):
            async with asyncio.timeout(10):
                while ended is None:
                    message = await ws.recv()
                    if isinstance(message, str) and json.loads(message)["type"] == "ended":
                        ended = json.loads(message)
        assert ended is not None and ended["reason"] == "error"
        assert await close_code(ws) == 1011
    await asyncio.sleep(2)
    assert fake_desktop.clipboard() == BEFORE
    assert (await closed_row()).end_reason == "error"
