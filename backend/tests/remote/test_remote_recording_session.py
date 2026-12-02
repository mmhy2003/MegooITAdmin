"""Every terminal is recorded, can be watched and can be ended: the recording of a session holds what was typed and
printed in order, the person is told how many watch, an Owner's request ends it, and a recording that fails or passes
its cap ends it too."""

import asyncio
import json
from uuid import UUID

import pytest
from auth_helpers import events, make_group, signed_in
from remote_helpers import next_text, open_terminal, read_until, recording_events, session_rows, terminal_server
from socket_helpers import close_code, connect, serving

from app.auth.sessions import COOKIE
from app.core.config import get_settings
from app.main import create_app
from app.remote import live, recording
from app.remote.recording import END, INPUT, OUTPUT, RESIZE, resize_data

PATH = "/api/ws/terminal"
OWNER = "owner@example.com"


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
async def terminal(api, clock, socket_base, fake_server):
    """An open terminal of the owner on the fake server: (ws, session id)."""
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            opened = await next_text(ws)
            assert opened["type"] == "opened"
            yield ws, UUID(opened["session_id"])


async def assert_ended(ws, reason: str, timeout: float = 5) -> dict:
    ended = await next_text(ws, timeout=timeout)
    assert (ended["type"], ended["reason"]) == ("ended", reason)
    assert await close_code(ws) == 1000
    return ended


async def test_a_session_replays_what_was_typed_and_printed_in_order(terminal):
    ws, session_id = terminal
    await ws.send(b"echo hi-$((40+2))\r")
    await read_until(ws, b"hi-42")
    await ws.send(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
    await ws.send(b"exit\r")
    ended = await assert_ended(ws, "exited")
    assert ended["note"] is None

    played = await recording_events(session_id)
    assert (played[0].kind, played[0].data) == (RESIZE, resize_data(80, 24))
    typed = next(i for i, e in enumerate(played) if e.kind == INPUT and b"echo" in e.data)
    resized = next(i for i, e in enumerate(played) if e.kind == RESIZE and e.data == resize_data(100, 30))
    assert typed < resized
    assert b"hi-42" in b"".join(e.data for e in played[typed:resized] if e.kind == OUTPUT)
    assert played[-1].kind == END
    assert [e.t_ms for e in played] == sorted(e.t_ms for e in played)

    (row,) = await session_rows()
    assert row.recording_bytes > 0
    (closed,) = await events("remote_session.closed")
    assert closed.result_detail["recording_bytes"] == row.recording_bytes


async def test_the_person_is_told_the_watcher_count(terminal):
    ws, session_id = terminal
    session = live.get(session_id)
    watcher = session.add_watcher()
    assert await next_text(ws) == {"type": "watchers", "count": 1}
    session.remove_watcher(watcher)
    assert await next_text(ws) == {"type": "watchers", "count": 0}


async def test_an_end_request_closes_it_terminated_with_the_note(terminal):
    ws, session_id = terminal
    session = live.get(session_id)
    session.request_end("Olive Owner", "stop now")
    ended = await assert_ended(ws, "terminated")
    assert ended["note"] == "stop now"
    (row,) = await session_rows()
    assert (row.end_reason, row.ended_by_name, row.end_note) == ("terminated", "Olive Owner", "stop now")
    assert live.get(session_id) is None
    assert session.closed.is_set()


async def test_a_failed_piece_ends_it_recording_failed(terminal, monkeypatch):
    ws, _ = terminal

    async def fails(*args, **kwargs):
        raise RuntimeError("the database is down")

    monkeypatch.setattr(recording, "write_piece", fails)
    await ws.send(b"echo still-here\r")
    await assert_ended(ws, "recording_failed", timeout=5)
    (row,) = await session_rows()
    assert row.end_reason == "recording_failed"


async def test_a_last_piece_not_written_leaves_the_size_unknown(terminal, monkeypatch):
    """A size would claim the stored pieces whole: the desktop's replay then tells the recording is cut short."""
    ws, _ = terminal

    async def fails(self):
        raise RuntimeError("the database is down")

    monkeypatch.setattr(recording.Recorder, "finish", fails)
    await ws.send(b"exit\r")
    await assert_ended(ws, "exited")
    (row,) = await session_rows()
    assert (row.end_reason, row.recording_bytes) == ("exited", None)
    (closed,) = await events("remote_session.closed")
    assert closed.result_detail["recording_bytes"] is None


@pytest.fixture
def small_cap(monkeypatch):
    """A cap of 1 MiB, set before the terminal opens."""
    monkeypatch.setattr(get_settings(), "recording_max_mb", 1)


async def test_the_cap_ends_it_recording_limit(small_cap, terminal):
    ws, _ = terminal
    await ws.send(b"head -c 3000000 /dev/zero | tr '\\0' x\r")
    await assert_ended(ws, "recording_limit", timeout=30)
    (row,) = await session_rows()
    assert row.end_reason == "recording_limit"


async def test_a_watcher_sees_live_output(terminal):
    ws, session_id = terminal
    watcher = live.get(session_id).add_watcher()
    assert await next_text(ws) == {"type": "watchers", "count": 1}
    await ws.send(b"echo seen-$((6*7))\r")
    seen = b""
    async with asyncio.timeout(5):
        while b"seen-42" not in seen:
            kind, value = await watcher.next()
            assert kind == "data"
            seen += value
