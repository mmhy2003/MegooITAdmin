"""WS /api/ws/desktop: a person with Connect desktop opens the fake desktop over RDP or VNC, signed in with a
password the backend keeps, and works it with the pointer and the keys. The desktop is a row with its opened and
closed events, and its recording replays as a Guacamole dump that holds the pointer and never a key."""

import json

import pytest
from auth_helpers import events, make_group, signed_in
from collector_helpers import eventually
from desktop_helpers import desktop_server, frames_until, next_text, open_desktop, recording_dump
from remote_helpers import session_rows
from socket_helpers import connect, serving

from app.auth.sessions import COOKIE
from app.desktop.guac import MARKER, encode
from app.main import create_app

PATH = "/api/ws/desktop"
OWNER = "owner@example.com"
# The person's pointer, at a place and with a button guacd itself never reports, and a key: "a" pressed. Each is
# released after: a key held on the fake desktop repeats into its xterm, and the busy screen slows every later test.
POINTER = encode("mouse", "123", "321", "1")
POINTER_UP = encode("mouse", "123", "321", "0")
KEY = encode("key", "97", "1")
KEY_UP = encode("key", "97", "0")
ACCOUNTS = {"rdp": "desk", "vnc": "VNC password"}


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def closed_row():
    async def closed() -> bool:
        rows = await session_rows()
        return len(rows) == 1 and rows[0].ended_at is not None

    await eventually(closed, timeout=15)
    (row,) = await session_rows()
    return row


@pytest.mark.parametrize("protocol", ["rdp", "vnc"])
async def test_a_full_desktop_is_a_row_with_both_events_and_a_recording(api, clock, socket_base, fake_desktop,
                                                                        protocol):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (user, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, protocol)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id, reason=" ticket 7 ") == {"type": "accepted"}
            opened = await next_text(ws, timeout=40)
            assert opened == {
                "type": "opened", "session_id": opened["session_id"], "protocol": protocol, "idle_seconds": 900,
                "clipboard": False, "drive": False,
            }
            await frames_until(ws, "sync")
            await ws.send(POINTER)
            await ws.send(KEY)
            await ws.send(KEY_UP)
            await ws.send(POINTER_UP)

    row = await closed_row()
    assert str(row.id) == opened["session_id"]
    assert (row.user_id, row.server_id, row.protocol, row.account, row.reason) == (
        user.id, server.id, protocol, ACCOUNTS[protocol], "ticket 7"
    )
    assert row.end_reason == "disconnected" and row.recording_bytes > 0
    port = fake_desktop.rdp_port if protocol == "rdp" else fake_desktop.vnc_port
    (open_event,) = await events("remote_session.opened")
    assert (open_event.result, open_event.reason) == ("success", "ticket 7")
    assert open_event.result_detail == {
        "account": ACCOUNTS[protocol], "address": fake_desktop.host, "port": port, "protocol": protocol
    }
    (closed,) = await events("remote_session.closed")
    assert (closed.result_detail["reason"], closed.result_detail["protocol"]) == ("disconnected", protocol)

    dump = await recording_dump(row.id)
    assert dump.endswith(MARKER)
    assert b"4.sync," in dump and POINTER in dump
    assert b"3.key," not in dump


async def test_a_text_frame_after_open_is_ignored(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            assert (await next_text(ws, timeout=40))["type"] == "opened"
            await frames_until(ws, "sync")
            await ws.send(json.dumps({"type": "resize", "cols": 1, "rows": 1}))
            await ws.send(POINTER)
            await ws.send(POINTER_UP)

    row = await closed_row()
    assert row.end_reason == "disconnected"
    assert POINTER in await recording_dump(row.id)
