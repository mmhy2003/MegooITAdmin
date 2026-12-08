"""WS /api/ws/terminal: a person with Connect SSH opens a login shell on the fake server, as one of its terminal
accounts, and types into it. Every refusal and failure is told, recorded and leaves no row, and opens no SSH sign-in
unless the policy allowed it; a shell that opened is a row with its opened and closed events."""

import json
import uuid

import pytest
from auth_helpers import (
    add_grant,
    code_for,
    events,
    make_group,
    make_server,
    make_user,
    other_client,
    sign_in,
    signed_in,
)
from collector_helpers import eventually
from remote_helpers import next_text, open_terminal, read_until, session_rows, set_accounts, set_policy, terminal_server
from socket_helpers import close_code, connect, serving
from sqlalchemy import select
from vault_door_helpers import forget_master_key
from websockets.exceptions import InvalidStatus

from app.auth.models import AuthSession
from app.auth.sessions import COOKIE, hash_token
from app.core.db import SessionLocal
from app.main import create_app
from app.remote import live
from app.remote.policy import SessionHours, SessionPolicy

PATH = "/api/ws/terminal"
ROUTE = "WS /api/ws/terminal"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
# The clock fixture's time, 2026-11-23 12:00 UTC, is a Monday.
WEEKENDS = SessionHours(days=[6, 7], **{"from": "08:00"}, to="18:00", time_zone="UTC")


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def opened_events() -> list:
    return await events("remote_session.opened")


async def assert_refused(ws, server_id, detail: str, **asked) -> None:
    assert await open_terminal(ws, server_id, **asked) == {"type": "refused", "detail": detail}
    assert await close_code(ws) == 1000


async def test_no_cookie_closes_4401(socket_base):
    async with connect(socket_base, PATH) as ws:
        assert await close_code(ws) == 4401


async def test_a_foreign_origin_gets_403(api, clock, socket_base):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        with pytest.raises(InvalidStatus) as refused:
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE), origin="http://evil.example"):
                pass
    assert refused.value.response.status_code == 403


async def test_a_full_session_as_ops_is_a_row_with_both_events(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (user, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id, reason=" deploy fix ") == {"type": "accepted"}
            opened = await next_text(ws)
            assert opened["type"] == "opened" and opened["idle_seconds"] == 900
            await ws.send(b"whoami\n")
            await read_until(ws, b"\rops\r\n")
            await ws.send(b"exit 0\n")
            ended = await next_text(ws)
            assert {key: ended[key] for key in ("type", "reason", "exit_status")} == {
                "type": "ended", "reason": "exited", "exit_status": 0
            }
            assert isinstance(ended["duration_seconds"], int)
            assert await close_code(ws) == 1000

    (row,) = await session_rows()
    assert str(row.id) == opened["session_id"]
    assert (row.user_id, row.server_id, row.account, row.reason) == (user.id, server.id, "ops", "deploy fix")
    assert (row.end_reason, row.exit_status) == ("exited", 0)
    assert row.ended_at is not None and row.source_ip == "127.0.0.1"
    (open_event,) = await opened_events()
    assert (open_event.result, open_event.reason) == ("success", "deploy fix")
    assert open_event.context == {"server_group_id": str(group.id), "remote_session": str(row.id)}
    assert open_event.result_detail == {
        "account": "ops", "address": fake_server.host, "port": fake_server.port, "protocol": "ssh"
    }
    (closed,) = await events("remote_session.closed")
    assert row.recording_bytes > 0
    assert closed.result_detail == {
        "reason": "exited", "duration_seconds": ended["duration_seconds"], "exit_status": 0,
        "recording_bytes": row.recording_bytes, "protocol": "ssh",
    }


async def test_a_resize_reaches_the_terminal(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            assert (await next_text(ws))["type"] == "opened"
            await ws.send(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
            await ws.send(b"stty size\n")
            await read_until(ws, b"30 100")


async def test_a_browser_that_leaves_ends_the_shell(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            assert (await next_text(ws))["type"] == "opened"
            await ws.send(b"sleep 300\n")
            await eventually(lambda: fake_server.processes("ops") >= 2, timeout=5)

    async def closed() -> bool:
        rows = await session_rows()
        return len(rows) == 1 and rows[0].end_reason == "disconnected"

    await eventually(closed, timeout=10)
    await eventually(lambda: fake_server.processes("ops") == 0, timeout=10)
    (event,) = await events("remote_session.closed")
    assert event.result_detail["reason"] == "disconnected"


async def test_an_unknown_server_is_not_found_without_an_event(api, clock, socket_base):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, uuid.uuid4(), "not_found")
    assert await opened_events() == [] and await events("access.denied") == []
    assert await session_rows() == []


async def test_a_hidden_group_is_not_found_and_recorded(api, clock, socket_base, fake_server):
    group = await make_group("production")
    server = await make_server(group.id, "web-1", address=fake_server.host, port=fake_server.port)
    await set_accounts(server.id, ["ops"])
    sign_ins = fake_server.sign_ins()
    async with signed_in(api, clock, OPERATOR) as (user, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "not_found")

    (denied,) = await events("access.denied")
    assert denied.actor_id == str(user.id)
    assert denied.result_detail == {"required": "group", "route": ROUTE, "server_ids": [str(server.id)]}
    assert await opened_events() == [] and await session_rows() == []
    assert fake_server.sign_ins() == sign_ins


async def test_no_connect_ssh_is_forbidden_and_recorded(api, clock, socket_base, fake_server):
    group = await make_group("production")
    server = await make_server(group.id, "web-1", address=fake_server.host, port=fake_server.port)
    await set_accounts(server.id, ["ops"])
    sign_ins = fake_server.sign_ins()
    async with signed_in(api, clock, OPERATOR) as (user, browser):
        await add_grant(user.id, group.id, "operator", connect_ssh=False)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "forbidden")

    (denied,) = await events("access.denied")
    assert (denied.actor_id, denied.result, denied.target_id) == (str(user.id), "failure", str(server.id))
    assert denied.context == {"server_group_id": str(group.id)}
    assert denied.result_detail == {"required": "connect_ssh", "route": ROUTE}
    assert await opened_events() == [] and await session_rows() == []
    assert fake_server.sign_ins() == sign_ins


async def assert_attempt(server, refusal: str, account: str = "ops", reason: str | None = None) -> None:
    (event,) = await opened_events()
    assert (event.result, event.target_id, event.reason) == ("failure", str(server.id), reason)
    assert event.context == {"server_group_id": str(server.server_group_id)}
    assert event.result_detail == {
        "reason": refusal, "account": account, "address": server.address, "port": server.port, "protocol": "ssh"
    }
    assert await session_rows() == []


async def test_a_windows_server_is_refused(api, clock, socket_base):
    group = await make_group("staging")
    server = await make_server(group.id, "win-1", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "not_an_ssh_server")
    await assert_attempt(server, "not_an_ssh_server")


async def test_a_server_without_a_pinned_key_is_refused(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1", address=fake_server.host, port=fake_server.port)
    await set_accounts(server.id, ["ops"])
    sign_ins = fake_server.sign_ins()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "host_key_not_pinned")
    await assert_attempt(server, "host_key_not_pinned")
    assert fake_server.sign_ins() == sign_ins


async def test_an_account_not_listed_is_refused(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "account_not_allowed", account="megoo")
    await assert_attempt(server, "account_not_allowed", account="megoo")
    assert fake_server.sign_ins() == sign_ins


async def test_outside_the_allowed_hours_is_refused(api, clock, socket_base, fake_server):
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(hours=WEEKENDS))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "outside_allowed_hours")
    await assert_attempt(server, "outside_allowed_hours")
    assert fake_server.sign_ins() == sign_ins


@pytest.mark.parametrize("reason", [None, "   "])
async def test_a_missing_reason_is_refused_when_required(api, clock, socket_base, fake_server, reason):
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(require_reason=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "reason_required", reason=reason)
    await assert_attempt(server, "reason_required")
    assert fake_server.sign_ins() == sign_ins


async def test_a_second_factor_is_required_until_a_right_code(api, clock, socket_base, fake_server):
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(require_second_factor=True))
    _, secret = await make_user(email=OWNER, platform_role="owner")
    async with other_client(api) as browser:
        await sign_in(browser, clock, secret, email=OWNER)
        server = await terminal_server(browser, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, "second_factor_required")
        await assert_attempt(server, "second_factor_required")
        assert fake_server.sign_ins() == sign_ins

        code = {"code": code_for(secret, clock.now)}
        given = await browser.post(f"/api/server-groups/{group.id}/second-factor", json=code)
        assert given.status_code == 200, given.text
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            assert (await next_text(ws))["type"] == "opened"


@pytest.mark.parametrize(
    "message",
    [
        "{not json",
        json.dumps({"type": "resize", "cols": 80, "rows": 24}),
        json.dumps({"type": "open", "account": "ops", "reason": None, "cols": 80, "rows": 24}),
        json.dumps(
            {"type": "open", "server_id": str(uuid.uuid4()), "account": "ops", "reason": "x" * 501, "cols": 80,
             "rows": 24}
        ),
    ],
    ids=["bad_json", "resize_first", "missing_field", "reason_over_500"],
)
async def test_an_invalid_first_message_is_refused_without_an_event(api, clock, socket_base, message):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(message)
            assert await next_text(ws) == {"type": "refused", "detail": "invalid_message"}
            assert await close_code(ws) == 1000
    assert await opened_events() == [] and await events("access.denied") == []


async def test_no_open_in_time_is_refused(api, clock, socket_base, monkeypatch):
    monkeypatch.setattr("app.remote.terminal.OPEN_TIMEOUT", 0.2)
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await next_text(ws) == {"type": "refused", "detail": "invalid_message"}
            assert await close_code(ws) == 1000
    assert await opened_events() == []


async def test_an_account_without_the_key_fails_key_refused(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id, accounts=("megoo-docker",))
        with fake_server.hidden("/home/megoo-docker/.ssh/authorized_keys"):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert await open_terminal(ws, server.id, account="megoo-docker") == {"type": "accepted"}
                assert await next_text(ws) == {"type": "failed", "detail": "key_refused"}
                assert await close_code(ws) == 1000
    await assert_attempt(server, "key_refused", account="megoo-docker")


async def test_a_changed_host_key_fails_and_flags_the_server(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        fake_server.swap_host_key()
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            assert await next_text(ws) == {"type": "failed", "detail": "host_key_changed"}
            assert await close_code(ws) == 1000
    await assert_attempt(server, "host_key_changed")
    assert len(await events("server.host_key_mismatch")) == 1
    assert fake_server.sign_ins() == sign_ins


async def test_a_session_whose_key_cannot_be_sealed_fails_vault_unavailable(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        await forget_master_key()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            assert await next_text(ws) == {"type": "failed", "detail": "vault_unavailable"}
            assert await close_code(ws) == 1000
    await assert_attempt(server, "vault_unavailable")
    await eventually(lambda: fake_server.processes("ops") == 0, timeout=10)


async def test_opened_says_whether_file_transfer_is_on(api, clock, socket_base, fake_server):
    on, off = await make_group("staging"), await make_group("production")
    await set_policy(on.id, SessionPolicy(file_transfer=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        allowed = await terminal_server(browser, fake_server, on.id, name="shell-1")
        plain = await terminal_server(browser, fake_server, off.id, name="shell-2")
        for server, file_transfer in ((allowed, True), (plain, False)):
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert await open_terminal(ws, server.id) == {"type": "accepted"}
                opened = await next_text(ws)
                assert opened["type"] == "opened" and opened["file_transfer"] is file_transfer


async def test_the_live_session_holds_its_files_account_and_sign_in(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server = await terminal_server(browser, fake_server, group.id)
        cookie = browser.cookies.get(COOKIE)
        async with SessionLocal() as db:
            auth_session = await db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(cookie)))
        async with connect(socket_base, PATH, cookie) as ws:
            assert await open_terminal(ws, server.id) == {"type": "accepted"}
            opened = await next_text(ws)
            live_session = live.get(uuid.UUID(opened["session_id"]))
            assert live_session.account == "ops"
            assert live_session.auth_session_id == auth_session.id
            files = live_session.files
            assert files is not None and not files.closed
        await eventually(lambda: files.closed, timeout=10)
