"""How an open desktop ends: idle, the recheck (signed out, no longer allowed, the account or the desktop gone, the
certificate flagged), the recording's cap and a piece not written, an Owner, the server's side, and a frame too large.
guacd's connection is closed at every end. Terminals and desktops count together towards a person's open sessions."""

import asyncio
import contextlib
import itertools
import json
import time
import uuid

import pytest
from auth_helpers import add_grant, events, make_group, set_switch, signed_in
from desktop_helpers import desktop_server, frames_until, next_text, open_desktop
from remote_helpers import open_terminal, session_rows, set_policy, terminal_server
from socket_helpers import close_code, connect, serving
from sqlalchemy import func, update
from websockets.exceptions import ConnectionClosed

from app.auth.sessions import COOKIE
from app.core.config import Settings
from app.core.db import SessionLocal
from app.desktop.guac import GuacdConnection, Parser, encode
from app.inventory.models import Server
from app.main import create_app
from app.remote import live, recording
from app.remote.policy import SessionPolicy

PATH = "/api/ws/desktop"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
MOUSE = encode("mouse", "10", "10", "0")
SYNC = encode("sync", "1")


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture(autouse=True)
def guacd_closes(monkeypatch) -> list[GuacdConnection]:
    """Every guacd connection closed, in order: each end closes the desktop's connection."""
    closed: list[GuacdConnection] = []
    close = GuacdConnection.close

    async def counted(self) -> None:
        closed.append(self)
        await close(self)

    monkeypatch.setattr(GuacdConnection, "close", counted)
    return closed


@pytest.fixture
def short_ticks(monkeypatch):
    monkeypatch.setattr("app.desktop.socket.WATCH_EVERY", 0.05)
    monkeypatch.setattr("app.desktop.socket.RECHECK_EVERY", 0.2)


async def opened_desktop(ws, server_id, account_id) -> uuid.UUID:
    assert await open_desktop(ws, server_id, account_id) == {"type": "accepted"}
    opened = await next_text(ws, timeout=40)
    assert opened["type"] == "opened"
    await frames_until(ws, "sync")
    return uuid.UUID(opened["session_id"])


async def next_ended(ws, timeout: float = 10, *, answer_syncs: bool = False) -> dict:
    """The ended message, past the binary frames and the watchers messages before it. With answer_syncs the browser
    is a live one: it answers each sync guacd sends and moves the pointer after 2 quiet seconds."""
    parser = Parser()
    async with asyncio.timeout(timeout):
        while True:
            try:
                async with asyncio.timeout(2):
                    message = await ws.recv()
            except TimeoutError:
                if answer_syncs:
                    with contextlib.suppress(ConnectionClosed):
                        await ws.send(MOUSE)
                continue
            if isinstance(message, bytes):
                for instruction, _ in parser.feed(message) if answer_syncs else []:
                    if instruction.opcode == "sync":
                        with contextlib.suppress(ConnectionClosed):
                            await ws.send(encode("sync", instruction.args[0]))
                continue
            text = json.loads(message)
            if text["type"] == "ended":
                return text


async def assert_ended(ws, reason: str, code: int = 1000, timeout: float = 10) -> dict:
    ended = await next_ended(ws, timeout)
    assert ended["reason"] == reason
    assert await close_code(ws) == code
    return ended


async def assert_closed_row(reason: str, guacd_closes: list) -> None:
    (row,) = await session_rows()
    assert row.end_reason == reason and row.ended_at is not None
    (closed,) = await events("remote_session.closed")
    assert closed.result_detail["reason"] == reason
    assert len(guacd_closes) == 1


def go_idle(session_id: uuid.UUID, left: float = 0.0) -> None:
    """Moves the session's idle clock back, so that it ends idle in `left` seconds unless it is active."""
    live.get(session_id).last_active = time.monotonic() - 60 + left


@pytest.fixture
async def owner_desktop(api, clock, socket_base, fake_desktop, short_ticks):
    """The Owner in an open VNC desktop of a group with an idle timeout of a minute: (browser, ws, session_id)."""
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(idle_minutes=1))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            yield browser, ws, await opened_desktop(ws, server.id, account_id)


async def test_a_desktop_nobody_works_ends_idle(owner_desktop, guacd_closes):
    _, ws, session_id = owner_desktop
    go_idle(session_id)
    await assert_ended(ws, "idle")
    await assert_closed_row("idle", guacd_closes)


async def send_every(ws, raw: bytes, seconds: float) -> None:
    with contextlib.suppress(ConnectionClosed):
        for _ in itertools.count():
            await ws.send(raw)
            await asyncio.sleep(seconds)


async def test_the_pointer_keeps_a_desktop_open_and_syncs_do_not(owner_desktop, guacd_closes):
    _, ws, session_id = owner_desktop
    for _ in range(5):
        go_idle(session_id, left=0.5)
        await ws.send(MOUSE)
        await asyncio.sleep(0.7)
    assert (await session_rows())[0].ended_at is None
    go_idle(session_id, left=0.5)
    syncing = asyncio.create_task(send_every(ws, SYNC, 0.02))
    try:
        await assert_ended(ws, "idle")
    finally:
        syncing.cancel()
    await assert_closed_row("idle", guacd_closes)


async def test_a_drive_action_keeps_a_desktop_open(owner_desktop):
    _, ws, session_id = owner_desktop
    for _ in range(5):
        go_idle(session_id, left=0.5)
        live.get(session_id).touch()
        await asyncio.sleep(0.7)
    assert (await session_rows())[0].ended_at is None


async def test_an_owner_ends_it_terminated_with_the_note(owner_desktop, guacd_closes):
    browser, ws, session_id = owner_desktop
    answer = await browser.post(f"/api/remote-sessions/{session_id}/terminate", json={"reason": " enough "})
    assert (answer.status_code, answer.json()) == (200, {"closed": True})
    ended = await assert_ended(ws, "terminated")
    assert ended["note"] == "enough"
    await assert_closed_row("terminated", guacd_closes)
    (row,) = await session_rows()
    assert (row.ended_by_name, row.end_note) == ("owner", "enough")
    assert live.get(session_id) is None


async def test_a_frame_over_64_kib_closes_1009(owner_desktop, guacd_closes):
    _, ws, _ = owner_desktop
    await ws.send(b"x" * 65_537)
    assert await close_code(ws) == 1009
    await assert_closed_row("disconnected", guacd_closes)


async def test_a_text_over_4_kib_closes_1009(owner_desktop, guacd_closes):
    _, ws, _ = owner_desktop
    await ws.send("x" * 4097)
    assert await close_code(ws) == 1009
    await assert_closed_row("disconnected", guacd_closes)


async def test_the_desktop_ending_on_the_server_ends_it(api, clock, socket_base, fake_desktop, guacd_closes):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_desktop(ws, server.id, account_id)
            # x11vnc drops its clients and goes on serving. The person answers guacd's syncs and moves the pointer
            # meanwhile, so guacd does not drop them as not responding: the end comes from the server's side.
            dropped = await asyncio.to_thread(fake_desktop.exec, "x11vnc", "-display", ":0", "-R", "disconnect:all")
            assert dropped.returncode == 0, dropped.stderr
            ended = await next_ended(ws, timeout=30, answer_syncs=True)
            assert ended["reason"] in ("server_closed", "connection_lost")
            assert await close_code(ws) == 1000
    await assert_closed_row(ended["reason"], guacd_closes)


# The recheck.


@pytest.fixture
async def operator_desktop(api, clock, socket_base, fake_desktop, short_ticks):
    """An operator with Connect desktop in staging, in an open RDP desktop of a server the Owner prepared:
    (grant, server, account_id, owner browser, operator browser, ws)."""
    group = await make_group("staging")
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, OPERATOR) as (user, browser),
    ):
        server, account_id = await desktop_server(owner, fake_desktop, group.id, "rdp")
        grant = await add_grant(user.id, group.id, "operator", connect_rdp=True)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_desktop(ws, server.id, account_id)
            yield grant, server, account_id, owner, browser, ws


async def test_losing_connect_desktop_ends_it_forbidden(operator_desktop, guacd_closes):
    grant, *_, ws = operator_desktop
    await set_switch(grant.id, "connect_rdp", False)
    await assert_ended(ws, "forbidden")
    await assert_closed_row("forbidden", guacd_closes)


async def test_the_account_removed_ends_it_account_not_allowed(operator_desktop, guacd_closes):
    _, server, account_id, owner, _, ws = operator_desktop
    removed = await owner.delete(f"/api/servers/{server.id}/desktop-accounts/{account_id}")
    assert removed.status_code == 204, removed.text
    await assert_ended(ws, "account_not_allowed")
    await assert_closed_row("account_not_allowed", guacd_closes)


async def test_a_flagged_certificate_ends_it_host_key_changed(operator_desktop, guacd_closes):
    _, server, *_, ws = operator_desktop
    async with SessionLocal() as db:
        await db.execute(update(Server).where(Server.id == server.id).values(host_key_changed_at=func.now()))
        await db.commit()
    await assert_ended(ws, "host_key_changed")
    await assert_closed_row("host_key_changed", guacd_closes)


async def test_a_server_that_no_longer_offers_a_desktop_ends_it_desktop_off(operator_desktop, guacd_closes):
    _, server, *_, ws = operator_desktop
    async with SessionLocal() as db:
        await db.execute(update(Server).where(Server.id == server.id).values(os="linux"))
        await db.commit()
    await assert_ended(ws, "desktop_off")
    await assert_closed_row("desktop_off", guacd_closes)


async def test_a_server_moved_out_of_sight_ends_it_not_found(operator_desktop, guacd_closes):
    _, server, *_, ws = operator_desktop
    hidden = await make_group("production")
    async with SessionLocal() as db:
        await db.execute(update(Server).where(Server.id == server.id).values(server_group_id=hidden.id))
        await db.commit()
    await assert_ended(ws, "not_found")
    await assert_closed_row("not_found", guacd_closes)


async def test_signing_out_ends_it_signed_out_with_4401(operator_desktop, guacd_closes):
    *_, browser, ws = operator_desktop
    assert (await browser.post("/api/auth/logout")).status_code < 300
    await assert_ended(ws, "signed_out", code=4401)
    await assert_closed_row("signed_out", guacd_closes)


# The recording.


async def test_the_cap_ends_it_recording_limit(api, clock, socket_base, fake_desktop, monkeypatch, guacd_closes):
    monkeypatch.setattr(Settings, "desktop_recording_max_bytes", lambda self: 1)
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            await assert_ended(ws, "recording_limit", timeout=40)
    await assert_closed_row("recording_limit", guacd_closes)


async def test_a_piece_not_written_ends_it_recording_failed(owner_desktop, monkeypatch, guacd_closes):
    _, ws, _ = owner_desktop

    async def fails(*args, **kwargs):
        raise RuntimeError("the database is down")

    monkeypatch.setattr(recording, "write_piece", fails)
    await assert_ended(ws, "recording_failed", timeout=recording.FLUSH_EVERY + 5)
    await assert_closed_row("recording_failed", guacd_closes)


# The limit of open sessions.


async def test_terminals_and_desktops_count_together(api, clock, socket_base, fake_desktop, fake_server, monkeypatch):
    monkeypatch.setattr("app.remote.sessions.MAX_OPEN", 2)
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        shell = await terminal_server(browser, fake_server, group.id)
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        cookie = browser.cookies.get(COOKIE)
        async with (
            connect(socket_base, "/api/ws/terminal", cookie) as terminal,
            connect(socket_base, PATH, cookie) as ws,
        ):
            assert await open_terminal(terminal, shell.id) == {"type": "accepted"}
            assert (await next_text(terminal))["type"] == "opened"
            await opened_desktop(ws, server.id, account_id)
            async with connect(socket_base, PATH, cookie) as third:
                refused = await open_desktop(third, server.id, account_id)
                assert refused == {"type": "refused", "detail": "too_many_sessions"}
            async with connect(socket_base, "/api/ws/terminal", cookie) as fourth:
                refused = await open_terminal(fourth, shell.id)
                assert refused == {"type": "refused", "detail": "too_many_sessions"}
    assert len(await session_rows()) == 2
