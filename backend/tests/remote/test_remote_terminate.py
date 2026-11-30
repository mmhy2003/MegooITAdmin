"""An Owner ends a live terminal session: the route records remote_session.terminated, the bridge ends the session and
closes its row with who ended it and why, and the person's socket hears it."""

from uuid import UUID, uuid4

import pytest
from auth_helpers import add_grant, events, make_group, signed_in
from remote_helpers import next_text, open_terminal, session_rows, terminal_server
from socket_helpers import close_code, connect, serving

from app.auth.sessions import COOKIE
from app.main import create_app
from app.remote import live

PATH = "/api/ws/terminal"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"


def _url(session_id) -> str:
    return f"/api/remote-sessions/{session_id}/terminate"


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def opened_terminal(ws, server_id) -> UUID:
    assert await open_terminal(ws, server_id) == {"type": "accepted"}
    opened = await next_text(ws)
    assert opened["type"] == "opened"
    return UUID(opened["session_id"])


async def assert_terminated(ws, note: str | None) -> None:
    while (ended := await next_text(ws))["type"] == "watchers":
        pass
    assert (ended["type"], ended["reason"], ended["note"]) == ("ended", "terminated", note)
    assert await close_code(ws) == 1000


async def test_an_owner_ends_a_live_session(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (owner, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            session_id = await opened_terminal(ws, server.id)
            watcher = live.get(session_id).add_watcher()
            answer = await browser.post(_url(session_id), json={"reason": " done here "})
            assert (answer.status_code, answer.json()) == (200, {"closed": True})
            await assert_terminated(ws, "done here")
        while (item := await watcher.next())[0] != "ended":
            pass
        assert item == ("ended", "terminated")
        (row,) = await session_rows()
        assert (row.end_reason, row.ended_by_name, row.end_note) == ("terminated", "owner", "done here")
        (terminated,) = await events("remote_session.terminated")
        (closed,) = await events("remote_session.closed")
        assert terminated.seq < closed.seq
        assert (terminated.actor_id, terminated.reason) == (str(owner.id), "done here")
        assert terminated.context["remote_session"] == str(session_id)
        assert closed.result_detail["ended_by"] == "owner"

        again = await browser.post(_url(session_id), json={"reason": "again"})
        assert (again.status_code, again.json()) == (409, {"detail": "not_live"})
        assert len(await events("remote_session.terminated")) == 1


async def test_an_unknown_session_is_not_live(api, clock):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        answer = await browser.post(_url(uuid4()), json={})
        assert (answer.status_code, answer.json()) == (409, {"detail": "not_live"})
    assert await events("remote_session.terminated") == []


@pytest.mark.parametrize("body", [None, {"reason": None}])
async def test_without_a_reason_the_note_is_null(api, clock, socket_base, fake_server, body):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            session_id = await opened_terminal(ws, server.id)
            answer = await browser.post(_url(session_id), json=body) if body else await browser.post(_url(session_id))
            assert (answer.status_code, answer.json()) == (200, {"closed": True})
            await assert_terminated(ws, None)
    (row,) = await session_rows()
    assert (row.end_reason, row.end_note) == ("terminated", None)
    (terminated,) = await events("remote_session.terminated")
    assert terminated.reason is None


async def test_a_reason_over_500_characters_is_refused(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            session_id = await opened_terminal(ws, server.id)
            answer = await browser.post(_url(session_id), json={"reason": "x" * 501})
            assert answer.status_code == 422
            assert live.get(session_id) is not None
    assert await events("remote_session.terminated") == []


async def test_an_auditor_and_the_sessions_operator_get_403(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
    async with (
        signed_in(api, clock, OPERATOR) as (operator, as_operator),
        signed_in(api, clock, "auditor@example.com", "auditor") as (auditor, as_auditor),
    ):
        await add_grant(operator.id, group.id, "operator", connect_ssh=True)
        async with connect(socket_base, PATH, as_operator.cookies.get(COOKIE)) as ws:
            session_id = await opened_terminal(ws, server.id)
            for client in (as_auditor, as_operator):
                answer = await client.post(_url(session_id), json={"reason": "no"})
                assert (answer.status_code, answer.json()) == (403, {"detail": "forbidden"})
            assert live.get(session_id) is not None
    route = "POST /api/remote-sessions/{session_id}/terminate"
    denied = await events("access.denied")
    assert [(e.actor_id, e.result_detail) for e in denied] == [
        (str(auditor.id), {"required": "owner", "route": route}),
        (str(operator.id), {"required": "owner", "route": route}),
    ]
    assert await events("remote_session.terminated") == []
