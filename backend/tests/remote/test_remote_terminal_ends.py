"""How an open terminal ends besides an exit: idle, signed out, no longer allowed, a frame too large, a killed session,
and an audit event that cannot be recorded. The limit of open terminals, and a flood of output to a slow browser."""

import asyncio
import contextlib
import itertools
import json
import logging
import uuid

import pytest
from auth_helpers import add_grant, events, make_group, set_switch, signed_in
from collector_helpers import eventually
from remote_helpers import next_text, open_terminal, read_until, session_rows, set_accounts, set_policy, terminal_server
from socket_helpers import close_code, connect, serving
from sqlalchemy import delete, update
from websockets.exceptions import ConnectionClosed

from app.auth.sessions import COOKIE
from app.core.db import SessionLocal
from app.inventory.models import Server
from app.main import create_app
from app.remote import live
from app.remote.policy import SessionPolicy

PATH = "/api/ws/terminal"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
KIB_64 = 65_536


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
def short_idle(monkeypatch):
    monkeypatch.setattr("app.remote.terminal.idle_seconds", lambda minutes: 0.5)
    monkeypatch.setattr("app.remote.terminal.WATCH_EVERY", 0.05)


@pytest.fixture
def short_recheck(monkeypatch):
    monkeypatch.setattr("app.remote.terminal.RECHECK_EVERY", 0.2)


async def opened_terminal(ws, server_id) -> dict:
    assert await open_terminal(ws, server_id) == {"type": "accepted"}
    opened = await next_text(ws)
    assert opened["type"] == "opened"
    return opened


async def assert_ended(ws, reason: str, code: int = 1000, timeout: float = 5) -> dict:
    ended = await next_text(ws, timeout=timeout)
    assert (ended["type"], ended["reason"]) == ("ended", reason)
    assert await close_code(ws) == code
    return ended


async def assert_closed_row(reason: str) -> None:
    (row,) = await session_rows()
    assert row.end_reason == reason and row.ended_at is not None
    (closed,) = await events("remote_session.closed")
    assert closed.result_detail["reason"] == reason


async def test_a_terminal_nobody_types_in_ends_idle(api, clock, socket_base, fake_server, short_idle):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_terminal(ws, server.id)
            await assert_ended(ws, "idle")
    await assert_closed_row("idle")


async def resize_every(ws, seconds: float) -> None:
    with contextlib.suppress(ConnectionClosed):
        for size in itertools.count():
            await ws.send(json.dumps({"type": "resize", "cols": 80 + size % 20, "rows": 24}))
            await asyncio.sleep(seconds)


async def test_typing_keeps_a_terminal_open_and_resizes_do_not(api, clock, socket_base, fake_server, short_idle):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_terminal(ws, server.id)
            for _ in range(6):
                await ws.send(b"\n")
                await asyncio.sleep(0.2)
            assert (await session_rows())[0].ended_at is None
            resizing = asyncio.create_task(resize_every(ws, 0.2))
            try:
                await assert_ended(ws, "idle")
            finally:
                resizing.cancel()
    await assert_closed_row("idle")


async def test_the_idle_timeout_is_the_groups_at_open(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(idle_minutes=5))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await opened_terminal(ws, server.id))["idle_seconds"] == 300


async def test_a_later_policy_change_does_not_move_the_idle_timeout(api, clock, socket_base, fake_server, monkeypatch):
    monkeypatch.setattr("app.remote.terminal.idle_seconds", lambda minutes: minutes * 0.1)
    monkeypatch.setattr("app.remote.terminal.WATCH_EVERY", 0.05)
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(idle_minutes=5))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert (await opened_terminal(ws, server.id))["idle_seconds"] == 0.5
            await set_policy(group.id, SessionPolicy(idle_minutes=240))
            await assert_ended(ws, "idle", timeout=3)


async def test_a_touch_keeps_the_session_open_and_sends_active(api, clock, socket_base, fake_server, short_idle,
                                                               monkeypatch):
    monkeypatch.setattr("app.remote.terminal.ACTIVE_EVERY", 0.3)
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            live_session = live.get(uuid.UUID((await opened_terminal(ws, server.id))["session_id"]))
            texts = []

            async def collect() -> None:
                while True:
                    message = await ws.recv()
                    if isinstance(message, str):
                        texts.append(json.loads(message))

            collecting = asyncio.create_task(collect())
            try:
                for _ in range(8):
                    live_session.touch()
                    await asyncio.sleep(0.2)
                assert (await session_rows())[0].ended_at is None
            finally:
                collecting.cancel()
    assert texts and all(text == {"type": "active"} for text in texts)
    assert len(texts) <= 6  # at most once per ACTIVE_EVERY over 1.6 s


async def test_a_running_transfer_keeps_an_idle_session_open(api, clock, socket_base, fake_server, short_idle):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            live_session = live.get(uuid.UUID((await opened_terminal(ws, server.id))["session_id"]))
            async with live_session.files.transfer():
                await asyncio.sleep(1.5)
                assert (await session_rows())[0].ended_at is None
            await assert_ended(ws, "idle")
    await assert_closed_row("idle")


@pytest.fixture
async def operator_terminal(api, clock, socket_base, fake_server, short_recheck):
    """An operator with Connect SSH in staging, in an open terminal on a server the owner prepared: (grant, server,
    browser, ws)."""
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
    async with signed_in(api, clock, OPERATOR) as (user, browser):
        grant = await add_grant(user.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_terminal(ws, server.id)
            yield grant, server, browser, ws


async def test_losing_connect_ssh_ends_it_forbidden(operator_terminal):
    grant, _, _, ws = operator_terminal
    await set_switch(grant.id, "connect_ssh", False)
    await assert_ended(ws, "forbidden")
    await assert_closed_row("forbidden")


async def test_an_account_no_longer_listed_ends_it(operator_terminal):
    _, server, _, ws = operator_terminal
    await set_accounts(server.id, [])
    await assert_ended(ws, "account_not_allowed")
    await assert_closed_row("account_not_allowed")


async def test_a_deleted_server_ends_it_not_found_and_keeps_its_name(operator_terminal):
    _, server, _, ws = operator_terminal
    async with SessionLocal() as db:
        await db.execute(delete(Server).where(Server.id == server.id))
        await db.commit()
    await assert_ended(ws, "not_found")
    await assert_closed_row("not_found")
    (closed,) = await events("remote_session.closed")
    assert closed.target_name == server.name


async def test_a_server_moved_out_of_sight_ends_it_not_found(operator_terminal):
    _, server, _, ws = operator_terminal
    hidden = await make_group("production")
    async with SessionLocal() as db:
        await db.execute(update(Server).where(Server.id == server.id).values(server_group_id=hidden.id))
        await db.commit()
    await assert_ended(ws, "not_found")
    await assert_closed_row("not_found")


async def test_signing_out_ends_it_signed_out_with_4401(operator_terminal):
    _, _, browser, ws = operator_terminal
    assert (await browser.post("/api/auth/logout")).status_code < 300
    await assert_ended(ws, "signed_out", code=4401)
    await assert_closed_row("signed_out")


async def test_the_open_terminals_of_a_person_are_limited(api, clock, socket_base, fake_server, monkeypatch):
    monkeypatch.setattr("app.remote.sessions.MAX_OPEN", 2)
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        cookie = browser.cookies.get(COOKIE)
        async with connect(socket_base, PATH, cookie) as first, connect(socket_base, PATH, cookie) as second:
            await opened_terminal(first, server.id)
            await opened_terminal(second, server.id)
            async with connect(socket_base, PATH, cookie) as third:
                assert await open_terminal(third, server.id) == {"type": "refused", "detail": "too_many_sessions"}
                assert await close_code(third) == 1000
            refusals = [e for e in await events("remote_session.opened") if e.result == "failure"]
            assert [e.result_detail["reason"] for e in refusals] == ["too_many_sessions"]
            assert len(await session_rows()) == 2

            await first.send(b"exit\n")
            await assert_ended(first, "exited")
            async with connect(socket_base, PATH, cookie) as fourth:
                await opened_terminal(fourth, server.id)
    assert len(await session_rows()) == 3


async def test_a_frame_over_64_kib_closes_1009(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_terminal(ws, server.id)
            await ws.send(b"cat > /dev/null\n")
            await asyncio.sleep(0.3)
            await ws.send((b"x" * 63 + b"\n") * (KIB_64 // 64))
            await ws.send(b"\x03")
            await asyncio.sleep(0.3)  # ^C flushes what is typed after it
            await ws.send(b"echo still-$((1+1))\n")
            await read_until(ws, b"still-2")
            await ws.send(b"x" * (KIB_64 + 1))
            assert await close_code(ws) == 1009
    await assert_closed_row("disconnected")


async def test_an_open_that_cannot_be_recorded_closes_1011(api, clock, socket_base, fake_server, monkeypatch):
    async def fails(*args, **kwargs):
        raise RuntimeError("the audit chain is down")

    monkeypatch.setattr("app.remote.sessions.open_session", fails)
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            assert await close_code(ws) == 1011
    assert await session_rows() == []
    await eventually(lambda: fake_server.processes("ops") == 0, timeout=10)


async def test_a_close_that_cannot_be_recorded_closes_1011_and_logs(api, clock, socket_base, fake_server, monkeypatch,
                                                                    caplog):
    async def fails(*args, **kwargs):
        raise RuntimeError("the audit chain is down")

    monkeypatch.setattr("app.remote.sessions.close_session", fails)
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        with caplog.at_level(logging.ERROR, logger="app.remote.terminal"):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                await opened_terminal(ws, server.id)
                await ws.send(b"exit\n")
                assert await close_code(ws) == 1011
    (logged,) = [r for r in caplog.records if r.name == "app.remote.terminal"]
    assert logged.exc_info is not None


async def test_a_killed_ssh_session_ends_it(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_terminal(ws, server.id)
            await asyncio.to_thread(fake_server.kill_sessions, "ops")
            ended = await next_text(ws, timeout=10)
            assert ended["type"] == "ended" and ended["reason"] in ("connection_lost", "exited")
            assert await close_code(ws) == 1000
    (row,) = await session_rows()
    assert row.ended_at is not None and row.end_reason == ended["reason"]


async def test_a_flood_of_output_to_a_slow_browser_still_ends_exited(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await opened_terminal(ws, server.id)
            # More than the SSH window and the client's queue together, so the pause holds the shell back.
            await ws.send(b"yes | head -c 8000000\n")
            await asyncio.sleep(1)
            await ws.send(b"exit\n")
            await assert_ended(ws, "exited", timeout=120)
    await assert_closed_row("exited")

