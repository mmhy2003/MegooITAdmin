"""WS /api/ws/desktop: every refusal and every failure is told, recorded and leaves no row. A refusal is sent before
anything is connected, a failure after accepted; each is a remote_session.opened failure with its reason and protocol,
or an access.denied event when the person may not see the group or open a desktop. An audit event that cannot be
recorded closes the socket with 1011."""

import asyncio
import contextlib
import json
import socket
import subprocess
import uuid

import httpx
import pytest
from auth_helpers import (
    add_grant,
    certificate_line,
    code_for,
    events,
    make_group,
    make_server,
    make_user,
    other_client,
    sign_in,
    signed_in,
)
from conftest import owner_session
from desktop_helpers import desktop_server, next_text, open_desktop
from remote_helpers import a_source, session_rows, set_policy
from socket_helpers import close_code, connect, serving
from sqlalchemy import func, update
from vault_door_helpers import BACKEND_TOKEN, forget_master_key

from app.auth.sessions import COOKIE
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.desktop.models import DesktopAccount
from app.inventory.models import Server
from app.main import create_app
from app.remote import sessions
from app.remote.policy import SessionHours, SessionPolicy
from app.vault.door import VaultDoor, use_door
from app.vault.sealing import seal_value

PATH = "/api/ws/desktop"
ROUTE = "WS /api/ws/desktop"
OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
# The clock fixture's time, 2026-11-23 12:00 UTC, is a Monday.
WEEKENDS = SessionHours(days=[6, 7], **{"from": "08:00"}, to="18:00", time_zone="UTC")
LABELS = {"rdp": "desk", "vnc": "VNC password"}


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
def clear_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def closed_port() -> int:
    """A port of 127.0.0.1 nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def gateway_of(container: str) -> str:
    """The address of the host on the container's network: guacd, in the fake desktop's network, reaches the tests'
    own servers there."""
    found = subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.Gateway}} {{end}}", container],
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert found.returncode == 0, found.stderr
    return found.stdout.split()[0]


# A VNC server's side of the RFB 3.8 handshake without security, up to its ServerInit: a 64x64 screen of 32-bit
# true colour named "odd". guacd reports bytes that are not this handshake as it does a closed port (unreachable).
RFB_VERSION = b"RFB 003.008\n"
RFB_NO_SECURITY = bytes([1, 1])
RFB_SECURITY_OK = bytes(4)
RFB_SERVER_INIT = bytes.fromhex("0040 0040 2018 0001 00ff 00ff 00ff 1008 0000 0000 00000003") + b"odd"


@contextlib.asynccontextmanager
async def garbage_server(host: str):
    """A VNC server at host that signs in without security, then answers with a message type no VNC client knows.
    Yields its port."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            writer.write(RFB_VERSION)
            await reader.readexactly(len(RFB_VERSION))
            writer.write(RFB_NO_SECURITY)
            await reader.readexactly(1)
            writer.write(RFB_SECURITY_OK)
            await reader.readexactly(1)  # ClientInit
            writer.write(RFB_SERVER_INIT)
            writer.write(b"\xfe" * 64)
            await writer.drain()
            await reader.read(65_536)
        writer.close()

    server = await asyncio.start_server(answer, host, 0)
    async with server:
        yield server.sockets[0].getsockname()[1]


async def opened_events() -> list:
    return await events("remote_session.opened")


async def add_account(client, server_id, **body) -> uuid.UUID:
    added = await client.post(f"/api/servers/{server_id}/desktop-accounts", json=body)
    assert added.status_code == 201, added.text
    return uuid.UUID(added.json()["id"])


async def set_server(server_id, **values) -> Server:
    """Changes the server's columns without events, and returns it."""
    async with SessionLocal() as db:
        await db.execute(update(Server).where(Server.id == server_id).values(**values))
        await db.commit()
        return await db.get(Server, server_id)


async def assert_refused(ws, server_id, account_id, detail: str, **asked) -> None:
    assert await open_desktop(ws, server_id, account_id, **asked) == {"type": "refused", "detail": detail}
    assert await close_code(ws) == 1000


async def assert_failed(ws, server_id, account_id, detail: str, timeout: float = 40) -> None:
    assert await open_desktop(ws, server_id, account_id) == {"type": "accepted"}
    assert await next_text(ws, timeout=timeout) == {"type": "failed", "detail": detail}
    assert await close_code(ws) == 1000


def assert_attempt_event(event, server, refusal: str, *, account: str, protocol: str, port: int,
                         reason: str | None = None) -> None:
    assert (event.result, event.target_id, event.reason) == ("failure", str(server.id), reason)
    assert event.context == {"server_group_id": str(server.server_group_id)}
    assert event.result_detail == {
        "reason": refusal, "account": account, "address": server.address, "port": port, "protocol": protocol
    }


async def assert_attempt(server, refusal: str, *, account: str, protocol: str, port: int,
                         reason: str | None = None) -> None:
    (event,) = await opened_events()
    assert_attempt_event(event, server, refusal, account=account, protocol=protocol, port=port, reason=reason)
    assert await events("access.denied") == []
    assert await session_rows() == []


# Refused: nothing is connected.


async def test_an_unknown_server_is_not_found_without_an_event(api, clock, socket_base):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, uuid.uuid4(), uuid.uuid4(), "not_found")
    assert await opened_events() == [] and await events("access.denied") == []
    assert await session_rows() == []


async def test_a_hidden_group_is_not_found_and_recorded(api, clock, socket_base):
    group = await make_group("finance")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    async with signed_in(api, clock, OPERATOR) as (user, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, uuid.uuid4(), "not_found")

    (denied,) = await events("access.denied")
    assert denied.actor_id == str(user.id)
    assert denied.result_detail == {"required": "group", "route": ROUTE, "server_ids": [str(server.id)]}
    assert await opened_events() == [] and await session_rows() == []


async def test_no_connect_desktop_is_forbidden_and_recorded(api, clock, socket_base):
    group = await make_group("production")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    async with signed_in(api, clock, OPERATOR) as (user, browser):
        await add_grant(user.id, group.id, "operator", connect_rdp=False, connect_ssh=True)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, uuid.uuid4(), "forbidden")

    (denied,) = await events("access.denied")
    assert (denied.actor_id, denied.result, denied.target_id) == (str(user.id), "failure", str(server.id))
    assert denied.context == {"server_group_id": str(group.id)}
    assert denied.result_detail == {"required": "connect_rdp", "route": ROUTE}
    assert await opened_events() == [] and await session_rows() == []


async def test_a_linux_server_without_a_vnc_port_is_desktop_off(api, clock, socket_base):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    asked = uuid.uuid4()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, asked, "desktop_off")
    await assert_attempt(server, "desktop_off", account=str(asked), protocol="vnc", port=22)


async def test_a_windows_server_without_accounts_is_desktop_off(api, clock, socket_base):
    group = await make_group("staging")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    asked = uuid.uuid4()
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, asked, "desktop_off")
    await assert_attempt(server, "desktop_off", account=str(asked), protocol="rdp", port=3389)


async def test_a_certificate_not_pinned_is_refused(api, clock, socket_base):
    group = await make_group("staging")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        account_id = await add_account(browser, server.id, username="desk", password="pw-1")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "host_key_not_pinned")
    await assert_attempt(server, "host_key_not_pinned", account="desk", protocol="rdp", port=3389)


async def test_a_flagged_certificate_is_refused(api, clock, socket_base):
    group = await make_group("staging")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    await set_server(server.id, host_key=certificate_line(), host_key_pinned_at=func.now(),
                     host_key_changed_at=func.now())
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        account_id = await add_account(browser, server.id, username="desk", password="pw-1")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "host_key_changed")
    await assert_attempt(server, "host_key_changed", account="desk", protocol="rdp", port=3389)


async def test_an_account_of_another_server_is_refused(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, _ = await desktop_server(browser, fake_desktop, group.id, "vnc", name="desk-1")
        _, foreign = await desktop_server(browser, fake_desktop, group.id, "vnc", name="desk-2")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, foreign, "account_not_allowed")
    await assert_attempt(server, "account_not_allowed", account=str(foreign), protocol="vnc",
                         port=fake_desktop.vnc_port)


async def test_ten_open_sessions_of_both_kinds_are_too_many(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (user, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        shell = await make_server(group.id, "shell-1")
        for n in range(10):
            target, protocol = (shell, "ssh") if n % 2 else (server, "vnc")
            await sessions.open_session(target, user, account="ops", reason=None, source=a_source(),
                                        protocol=protocol)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "too_many_sessions")

    failures = [event for event in await opened_events() if event.result == "failure"]
    (event,) = failures
    assert_attempt_event(event, server, "too_many_sessions", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port)
    assert len(await session_rows()) == 10


async def test_outside_the_allowed_hours_is_refused(api, clock, socket_base, fake_desktop):
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(hours=WEEKENDS))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "outside_allowed_hours", reason="ticket 7")
    await assert_attempt(server, "outside_allowed_hours", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port, reason="ticket 7")


@pytest.mark.parametrize("reason", [None, "   "])
async def test_a_missing_reason_is_refused_when_required(api, clock, socket_base, fake_desktop, reason):
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(require_reason=True))
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "reason_required", reason=reason)
    await assert_attempt(server, "reason_required", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port)


async def test_a_second_factor_is_required_until_a_right_code(api, clock, socket_base, fake_desktop):
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(require_second_factor=True))
    _, secret = await make_user(email=OWNER, platform_role="owner")
    async with other_client(api) as browser:
        await sign_in(browser, clock, secret, email=OWNER)
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "second_factor_required")
        await assert_attempt(server, "second_factor_required", account=LABELS["vnc"], protocol="vnc",
                             port=fake_desktop.vnc_port)

        code = {"code": code_for(secret, clock.now)}
        given = await browser.post(f"/api/server-groups/{group.id}/second-factor", json=code)
        assert given.status_code == 200, given.text
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            assert (await next_text(ws, timeout=40))["type"] == "opened"


def an_open(**changes) -> str:
    message = {"type": "open", "server_id": str(uuid.uuid4()), "account_id": str(uuid.uuid4()), "reason": None,
               "width": 1024, "height": 768, "dpi": 96}
    return json.dumps(message | changes)


@pytest.mark.parametrize(
    "message",
    [
        an_open().encode(),
        "{not json",
        json.dumps({"type": "resize", "width": 1024, "height": 768}),
        an_open(width=10),
        an_open(dpi=1000),
        an_open(reason="x" * 501),
    ],
    ids=["binary", "bad_json", "resize_first", "width_10", "dpi_1000", "reason_over_500"],
)
async def test_an_invalid_first_message_is_refused_without_an_event(api, clock, socket_base, message):
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(message)
            assert await next_text(ws) == {"type": "refused", "detail": "invalid_message"}
            assert await close_code(ws) == 1000
    assert await opened_events() == [] and await events("access.denied") == []
    assert await session_rows() == []


async def test_no_open_in_time_is_refused(api, clock, socket_base, monkeypatch):
    monkeypatch.setattr("app.desktop.socket.OPEN_TIMEOUT", 0.2)
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await next_text(ws) == {"type": "refused", "detail": "invalid_message"}
            assert await close_code(ws) == 1000
    assert await opened_events() == [] and await session_rows() == []


# Failed: accepted, then the desktop did not open.


async def test_a_wrong_password_fails_sign_in_refused(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "rdp")
        changed = await browser.patch(f"/api/servers/{server.id}/desktop-accounts/{account_id}",
                                      json={"password": "not-the-password-1"})
        assert changed.status_code == 200, changed.text
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "sign_in_refused")
    await assert_attempt(server, "sign_in_refused", account=LABELS["rdp"], protocol="rdp",
                         port=fake_desktop.rdp_port)


async def test_a_server_at_a_closed_port_fails_unreachable(api, clock, socket_base):
    group = await make_group("staging")
    port = closed_port()
    server = await make_server(group.id, "dc-1", address="127.0.0.1", os="windows", port=port)
    server = await set_server(server.id, host_key=certificate_line(), host_key_pinned_at=func.now())
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        account_id = await add_account(browser, server.id, username="desk", password="pw-1")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "unreachable")
    await assert_attempt(server, "unreachable", account="desk", protocol="rdp", port=port)
    assert await events("server.host_key_mismatch") == []


async def test_a_changed_certificate_fails_flags_the_server_and_refuses_the_next(api, clock, socket_base,
                                                                                fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "rdp")
        pinned = fake_desktop.fingerprint()
        fake_desktop.swap_certificate()
        presented = fake_desktop.fingerprint()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "host_key_changed")
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_refused(ws, server.id, account_id, "host_key_changed")

    async with SessionLocal() as db:
        flagged = await db.get(Server, server.id)
    assert flagged.host_key_changed_at is not None and flagged.host_key_offered is not None
    (mismatch,) = await events("server.host_key_mismatch")
    # guacd's form, "sha256:" and lowercase hex pairs, against the event's "SHA256:" and uppercase ones.
    assert pinned != presented
    assert mismatch.result_detail["pinned_fingerprint"].lower() == pinned
    assert mismatch.result_detail["presented_fingerprint"].lower() == presented
    failed, refused = await opened_events()
    for event in (failed, refused):
        assert_attempt_event(event, server, "host_key_changed", account=LABELS["rdp"], protocol="rdp",
                             port=fake_desktop.rdp_port)
    assert await session_rows() == []


async def test_guacd_down_fails_guacd_unavailable(api, clock, socket_base, fake_desktop, monkeypatch,
                                                  clear_settings):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        monkeypatch.setenv("GUACD_PORT", str(closed_port()))
        get_settings.cache_clear()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "guacd_unavailable")
    await assert_attempt(server, "guacd_unavailable", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port)


async def test_a_password_sealed_for_another_account_fails_undecryptable(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        async with owner_session() as db:
            moved = await seal_value(db, "desktop-password", uuid.uuid4(), b"vnc-pass")
            await db.execute(update(DesktopAccount).where(DesktopAccount.id == account_id).values(password=moved))
            await db.commit()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "undecryptable")
    await assert_attempt(server, "undecryptable", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port)


async def test_a_desktop_with_the_door_down_fails_vault_unavailable(api, clock, socket_base, fake_desktop):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        use_door(VaultDoor("http://vault-door:8101", BACKEND_TOKEN, transport=httpx.MockTransport(refuse)))
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "vault_unavailable")
    await assert_attempt(server, "vault_unavailable", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port)


async def test_a_session_whose_key_cannot_be_sealed_fails_vault_unavailable(api, clock, socket_base, fake_desktop):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        await forget_master_key()
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await assert_failed(ws, server.id, account_id, "vault_unavailable")
    await assert_attempt(server, "vault_unavailable", account=LABELS["vnc"], protocol="vnc",
                         port=fake_desktop.vnc_port)


async def test_a_vnc_port_answering_garbage_fails_desktop_error(api, clock, socket_base, fake_desktop):
    """guacd draws the blank screen of the ServerInit on one thread and reads the garbage on another, so which comes
    first is a race: either the attempt fails desktop_error without a row, or the desktop opens and ends at once,
    connection_lost, with its row closed."""
    group = await make_group("staging")
    host = gateway_of(fake_desktop.container)
    async with garbage_server(host) as port:
        server = await make_server(group.id, "odd-1", address=host)
        server = await set_server(server.id, connection_settings={"vnc_port": port})
        async with signed_in(api, clock, OWNER, "owner") as (_, browser):
            account_id = await add_account(browser, server.id, password="vnc-pass")
            async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
                assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
                first = await next_text(ws, timeout=40)
                if first["type"] == "opened":
                    ended = await next_text(ws, timeout=40)
                    assert (ended["type"], ended["reason"]) == ("ended", "connection_lost")
                else:
                    assert first == {"type": "failed", "detail": "desktop_error"}
                assert await close_code(ws) == 1000
    if first["type"] == "failed":
        await assert_attempt(server, "desktop_error", account=LABELS["vnc"], protocol="vnc", port=port)
        return
    (row,) = await session_rows()
    assert (row.server_id, row.protocol, row.end_reason) == (server.id, "vnc", "connection_lost")
    (closed,) = await events("remote_session.closed")
    assert closed.result_detail["reason"] == "connection_lost"
    assert await events("access.denied") == []


# An audit event that cannot be recorded.


async def fails(*args, **kwargs):
    raise RuntimeError("the audit chain is down")


async def test_a_refusal_that_cannot_be_recorded_closes_1011(api, clock, socket_base, monkeypatch):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        monkeypatch.setattr("app.remote.terminal.record_alone", fails)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(an_open(server_id=str(server.id)))
            assert await close_code(ws) == 1011
    assert await session_rows() == []


async def test_a_hidden_group_that_cannot_be_recorded_closes_1011(api, clock, socket_base, monkeypatch):
    group = await make_group("finance")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    async with signed_in(api, clock, OPERATOR) as (_, browser):
        monkeypatch.setattr("app.access.servers.record_alone", fails)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            await ws.send(an_open(server_id=str(server.id)))
            assert await close_code(ws) == 1011
    assert await session_rows() == []


async def test_a_failure_that_cannot_be_recorded_closes_1011(api, clock, socket_base, fake_desktop, monkeypatch,
                                                             clear_settings):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, browser):
        server, account_id = await desktop_server(browser, fake_desktop, group.id, "vnc")
        monkeypatch.setenv("GUACD_PORT", str(closed_port()))
        get_settings.cache_clear()
        monkeypatch.setattr("app.remote.terminal.record_alone", fails)
        async with connect(socket_base, PATH, browser.cookies.get(COOKIE)) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            assert await close_code(ws, timeout=40) == 1011
    assert await session_rows() == []
