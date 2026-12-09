"""An Owner watches a live terminal over WS /api/ws/terminal/watch: the tail then the live output and resizes, read
only, audited, at most five at once, dropped when too slow, and ended by the session's end or a recheck."""

import asyncio
import json
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from auth_helpers import add_grant, events, make_group, signed_in
from remote_helpers import next_text, open_terminal, recording_events, terminal_server
from socket_helpers import close_code, connect, serving
from sqlalchemy import update
from websockets.asyncio.client import ClientConnection

from app.auth.models import User
from app.auth.sessions import COOKIE
from app.core.db import SessionLocal
from app.main import create_app
from app.remote import live
from app.remote.recording import INPUT, OUTPUT

TERMINAL = "/api/ws/terminal"
PATH = "/api/ws/terminal/watch"
ROUTE = "WS /api/ws/terminal/watch"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
def short_recheck(monkeypatch):
    monkeypatch.setattr("app.remote.watch.RECHECK_EVERY", 0.2)


@dataclass
class Person:
    """An Operator's open terminal on the fake server, and the Owner's signed-in browser."""

    user: User
    session_id: UUID
    ws: ClientConnection
    owner: User
    owner_cookie: str
    owner_browser: object


@pytest.fixture
async def person(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, OWNER, "owner") as (owner, owner_browser),
        signed_in(api, clock, OPERATOR) as (user, browser),
    ):
        server = await terminal_server(owner_browser, fake_server, group.id)
        await add_grant(user.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, TERMINAL, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            opened = await next_text(ws)
            assert opened["type"] == "opened"
            yield Person(
                user, UUID(opened["session_id"]), ws, owner, owner_browser.cookies.get(COOKIE), owner_browser
            )


async def person_reads(ws, needle: bytes, timeout: float = 10) -> tuple[bytes, list[dict]]:
    """The person's output up to `needle`, and the text messages on the way."""
    seen, texts = b"", []
    async with asyncio.timeout(timeout):
        while needle not in seen:
            message = await ws.recv()
            if isinstance(message, str):
                texts.append(json.loads(message))
            else:
                seen += message
    return seen, texts


async def watcher_reads(ws, needle: bytes, timeout: float = 10) -> bytes:
    """The watcher's binary frames up to `needle`. A text message on the way fails the test."""
    seen = b""
    async with asyncio.timeout(timeout):
        while needle not in seen:
            message = await ws.recv()
            assert isinstance(message, bytes), f"{message} before {needle!r}"
            seen += message
    return seen


async def watch(ws, session_id) -> dict:
    await ws.send(json.dumps({"type": "watch", "session_id": str(session_id)}))
    return await next_text(ws)


async def assert_refused(ws, detail: str) -> None:
    assert await next_text(ws) == {"type": "refused", "detail": detail}
    assert await close_code(ws) == 1000


async def watchers_count(ws) -> int:
    """The person's next watchers message, past any output."""
    while (message := await next_text(ws))["type"] != "watchers":
        pass
    return message["count"]


async def test_no_cookie_closes_4401(socket_base):
    async with connect(socket_base, PATH) as ws:
        assert await close_code(ws) == 4401


async def test_an_owner_gets_watching_the_tail_then_live_output(socket_base, person):
    await person.ws.send(b"printf 'before-%s\\n' 1\n")
    await person_reads(person.ws, b"before-1")
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert await watch(ws, person.session_id) == {"type": "watching", "cols": 80, "rows": 24}
        tail = await ws.recv()
        assert isinstance(tail, bytes) and b"before-1" in tail
        assert await watchers_count(person.ws) == 1
        await person.ws.send(b"echo live-$((40+2))\n")
        await watcher_reads(ws, b"live-42")
    assert await watchers_count(person.ws) == 0

    (watched,) = await events("remote_session.watched")
    assert watched.actor_id == str(person.owner.id)
    assert watched.result_detail["user_id"] == str(person.user.id)
    assert watched.context["remote_session"] == str(person.session_id)


async def test_a_resize_by_the_person_reaches_the_watcher(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert (await watch(ws, person.session_id))["type"] == "watching"
        await person.ws.send(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
        assert await next_text(ws) == {"type": "resize", "cols": 100, "rows": 30}


async def test_the_end_of_the_session_ends_the_watch(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert (await watch(ws, person.session_id))["type"] == "watching"
        await person.ws.send(b"exit 0\n")
        assert await next_text(ws) == {"type": "ended", "reason": "exited"}
        assert await close_code(ws) == 1000


async def test_an_auditor_and_an_admin_are_refused_and_recorded(api, clock, socket_base, person):
    group = await make_group("other")
    async with (
        signed_in(api, clock, "auditor@example.com", "auditor") as (auditor, as_auditor),
        signed_in(api, clock, "ada@example.com") as (admin, as_admin),
    ):
        await add_grant(admin.id, group.id, "admin")
        for browser in (as_auditor, as_admin):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
                await assert_refused(ws, "forbidden")
    denied = await events("access.denied")
    assert [(e.actor_id, e.result_detail, e.target_type, e.target_id) for e in denied] == [
        (str(who.id), {"required": "owner", "route": ROUTE}, "remote_session", str(person.session_id))
        for who in (auditor, admin)
    ]
    assert await events("remote_session.watched") == []
    assert live.get(person.session_id).watchers == set()


async def test_an_unknown_session_is_not_found(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        await ws.send(json.dumps({"type": "watch", "session_id": str(uuid4())}))
        await assert_refused(ws, "not_found")
    assert await events("remote_session.watched") == []


async def test_an_ended_session_is_not_live(socket_base, person):
    await person.ws.send(b"exit 0\n")
    while (await next_text(person.ws))["type"] != "ended":
        pass
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
        await assert_refused(ws, "not_live")


async def test_a_desktop_is_not_a_terminal(socket_base, person):
    live.get(person.session_id).protocol = "rdp"
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
        await assert_refused(ws, "not_a_terminal")
    assert await events("remote_session.watched") == []
    assert live.get(person.session_id).watchers == set()


@pytest.mark.parametrize(
    "message",
    ["not json", json.dumps({"type": "watch"}), json.dumps({"type": "watch", "session_id": "x"}),
     json.dumps({"type": "open", "session_id": "6f1c2e0a-4b7d-4c1e-9a3f-2d5e8b7c9a10"}), b"\x00binary"],
)
async def test_an_invalid_first_message_is_refused(api, clock, socket_base, message):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(message)
            await assert_refused(ws, "invalid_message")
    assert await events("remote_session.watched") == []


async def test_an_extra_field_is_refused(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        await ws.send(json.dumps({"type": "watch", "session_id": str(person.session_id), "input": True}))
        await assert_refused(ws, "invalid_message")


async def test_no_watch_in_time_is_refused(api, clock, socket_base, monkeypatch):
    monkeypatch.setattr("app.remote.watch.WATCH_TIMEOUT", 0.2)
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, "invalid_message")


async def test_the_sixth_watcher_is_refused(socket_base, person):
    cookie = person.owner_cookie
    watchers = [connect(socket_base, PATH, cookie) for _ in range(live.MAX_WATCHERS)]
    opened = [await w.__aenter__() for w in watchers]
    try:
        for ws in opened:
            assert (await watch(ws, person.session_id))["type"] == "watching"
        async with connect(socket_base, PATH, cookie) as sixth:
            await sixth.send(json.dumps({"type": "watch", "session_id": str(person.session_id)}))
            await assert_refused(sixth, "too_many_watchers")
    finally:
        for w in watchers:
            await w.__aexit__(None, None, None)
    assert len(await events("remote_session.watched")) == live.MAX_WATCHERS


async def test_a_slow_watcher_is_dropped_and_the_session_goes_on(socket_base, person, monkeypatch):
    monkeypatch.setattr("app.remote.live.WATCHER_QUEUE_BYTES", 4096)
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert (await watch(ws, person.session_id))["type"] == "watching"
        await person.ws.send(b"yes | head -c 4000000; echo flood-$((1+1))\n")
        await person_reads(person.ws, b"flood-2", timeout=60)
        await person.ws.send(b"echo still-$((2+1))\n")
        await person_reads(person.ws, b"still-3")
        while isinstance(message := await asyncio.wait_for(ws.recv(), 10), bytes):
            pass
        assert json.loads(message) == {"type": "ended", "reason": "too_slow"}
        assert await close_code(ws) == 1000
    assert live.get(person.session_id).watchers == set()


async def test_what_a_watcher_sends_never_reaches_the_shell(socket_base, person):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert (await watch(ws, person.session_id))["type"] == "watching"
        await ws.send(b"touch /tmp/watch-canary\n")
        await ws.send(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
        await ws.send("echo watch-canary")
        await asyncio.sleep(0.3)
        await person.ws.send(b"stty size; [ -e /tmp/watch-canary ] && echo there-$((1+1)) || echo absent-$((2+2))\n")
        seen, _ = await person_reads(person.ws, b"-4\r\n")
    assert b"24 80" in seen and b"absent-4" in seen and b"there-2" not in seen
    assert b"touch" not in seen and b"echo watch-canary" not in seen
    await person.ws.send(b"exit 0\n")
    while (await next_text(person.ws))["type"] != "ended":
        pass
    played = await recording_events(person.session_id)
    typed = b"".join(e.data for e in played if e.kind == INPUT)
    assert b"touch" not in typed and b"echo watch-canary" not in typed
    assert b"touch /tmp" not in b"".join(e.data for e in played if e.kind == OUTPUT)


async def test_a_demoted_owner_is_ended_at_the_recheck(socket_base, person, short_recheck):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert (await watch(ws, person.session_id))["type"] == "watching"
        async with SessionLocal() as db:
            await db.execute(update(User).where(User.id == person.owner.id).values(platform_role=None))
            await db.commit()
        assert await next_text(ws) == {"type": "ended", "reason": "forbidden"}
        assert await close_code(ws) == 1000


async def test_signing_out_ends_it_signed_out_with_4401(socket_base, person, short_recheck):
    async with connect(socket_base, PATH, person.owner_cookie) as ws:
        assert (await watch(ws, person.session_id))["type"] == "watching"
        assert (await person.owner_browser.post("/api/auth/logout")).status_code < 300
        assert await next_text(ws) == {"type": "ended", "reason": "signed_out"}
        assert await close_code(ws) == 4401
