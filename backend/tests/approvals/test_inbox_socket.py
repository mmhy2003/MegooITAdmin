"""WS /api/ws/approvals: the sidebar number and the inbox's stamp of one signed-in person. The socket reads the database
on connect, at once on a hint of the inbox channel, on ticks and at the next expiry, and sends only what changed;
without Valkey the ticks still serve it."""

import asyncio
import json
import time
from uuid import UUID

import pytest
from approvals_helpers import make_approval, make_tool_call
from auth_helpers import add_grant, make_group, make_server, signed_in
from conftest import owner_session
from logs_helpers import receive
from socket_helpers import close_code, connect, serving
from sqlalchemy import text
from websockets.exceptions import InvalidStatus

from app.approvals import inbox_live
from app.auth.sessions import COOKIE
from app.main import create_app

PATH = "/api/ws/approvals"


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def nothing_for(ws, seconds: float) -> list[dict]:
    """Every message received in the next seconds."""
    received = []
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        try:
            received.append(json.loads(await asyncio.wait_for(ws.recv(), left)))
        except TimeoutError:
            break
    return received


async def propose(user_id: UUID, server, *, expires_in: str = "15 minutes") -> UUID:
    """A waiting change proposal of a new agent session of the person, with one step on the server."""
    tool_call_id = await make_tool_call(user_id)
    await make_approval(tool_call_id, server.id, "systemctl restart nginx", server_name=server.name,
                        expires_in=expires_in)
    return tool_call_id


async def test_no_cookie_closes_4401(socket_base):
    async with connect(socket_base, PATH) as ws:
        assert await close_code(ws) == 4401


async def test_a_foreign_origin_gets_403(api, clock, socket_base):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        with pytest.raises(InvalidStatus) as refused:
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE), origin="http://evil.example"):
                pass
    assert refused.value.response.status_code == 403


async def test_the_state_on_connect(api, clock, socket_base):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "ada@example.com") as (ada, browser):
        await add_grant(ada.id, group.id, "admin")
        async with signed_in(api, clock, "sam@example.com") as (sam, _):
            await propose(sam.id, web)
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                message = await receive(ws)
    assert message["type"] == "inbox"
    assert message["count"] == 1
    assert isinstance(message["stamp"], str) and message["stamp"]
    assert set(message) == {"type", "count", "stamp"}


async def test_a_hint_sends_the_new_state_at_once(api, clock, socket_base):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "ada@example.com") as (ada, browser):
        await add_grant(ada.id, group.id, "admin")
        async with signed_in(api, clock, "sam@example.com") as (sam, _):
            await propose(sam.id, web)
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                first = await receive(ws)
                await propose(sam.id, web)
                started = time.monotonic()
                await inbox_live.changed()
                second = await receive(ws, timeout=5)
                assert time.monotonic() - started < 2
    assert (first["count"], second["count"]) == (1, 2)
    assert second["stamp"] != first["stamp"]


async def test_without_valkey_the_tick_sends_it(api, clock, socket_base, monkeypatch):
    def no_valkey(settings=None):
        raise RuntimeError("Valkey is not set")

    monkeypatch.setattr("app.approvals.inbox_socket.TICK", 0.5)
    monkeypatch.setattr("app.approvals.inbox_socket.valkey_client", no_valkey)
    async with signed_in(api, clock, "olive@example.com", "owner") as (_, browser):
        group = await make_group("production")
        web = await make_server(group.id, "web-1")
        async with signed_in(api, clock, "sam@example.com") as (sam, _):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert (await receive(ws))["count"] == 0
                await propose(sam.id, web)
                started = time.monotonic()
                message = await receive(ws, timeout=3)
                assert time.monotonic() - started < 1.5
    assert message["count"] == 1


async def test_the_expiry_lowers_the_number(api, clock, socket_base):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (_, browser):
        async with signed_in(api, clock, "sam@example.com") as (sam, _):
            await propose(sam.id, web, expires_in="2 seconds")
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert (await receive(ws))["count"] == 1
                message = await receive(ws, timeout=4)
    assert message["count"] == 0


async def test_another_groups_change_sends_nothing(api, clock, socket_base):
    group, other = await make_group("production"), await make_group("staging")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "bea@example.com") as (bea, browser):
        await add_grant(bea.id, other.id, "admin")
        async with signed_in(api, clock, "sam@example.com") as (sam, _):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert (await receive(ws))["count"] == 0
                await propose(sam.id, web)
                await inbox_live.changed()
                assert await nothing_for(ws, 1.5) == []


async def test_the_recheck_closes_4401_when_the_session_ends(api, clock, socket_base, monkeypatch):
    monkeypatch.setattr("app.approvals.inbox_socket.RECHECK_EVERY", 0.5)
    async with signed_in(api, clock, "olive@example.com", "owner") as (olive, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await receive(ws)
            async with owner_session() as session:
                await session.execute(text("DELETE FROM auth_sessions WHERE user_id = :id"), {"id": olive.id})
                await session.commit()
            assert await close_code(ws) == 4401


async def test_a_message_from_the_browser_is_ignored(api, clock, socket_base):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (_, browser):
        async with signed_in(api, clock, "sam@example.com") as (sam, _):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert (await receive(ws))["count"] == 0
                for sent in ("not json", json.dumps({"type": "watch"}), "x" * 5000):
                    await ws.send(sent)
                assert await nothing_for(ws, 0.5) == []
                await propose(sam.id, web)
                await inbox_live.changed()
                message = await receive(ws)
    assert message["type"] == "inbox"
    assert message["count"] == 1
