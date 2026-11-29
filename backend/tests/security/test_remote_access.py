"""Nobody without Connect SSH in a server's group gets a shell, a refusal opens no SSH connection, and no frame or event
carries the platform's private key."""

import asyncio
import re

import pytest
from auth_helpers import add_grant, audit_rows, code_for, make_group, make_user, other_client, sign_in, signed_in
from remote_helpers import next_text, open_terminal, read_until, session_rows, set_policy, terminal_server
from socket_helpers import close_code, connect, serving
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.auth.sessions import COOKIE
from app.main import create_app
from app.remote.policy import SessionHours, SessionPolicy
from app.ssh import keys

PATH = "/api/ws/terminal"
OWNER = "owner@example.com"
# The clock fixture's time, 2026-11-23 12:00 UTC, is a Monday.
WEEKENDS = SessionHours(days=[6, 7], **{"from": "08:00"}, to="18:00", time_zone="UTC")
# A line of base64 this long in the key file is key material, never a header.
KEY_LINE = re.compile(r"^[A-Za-z0-9+/=]{20,}$")


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def first_answer(base: str, cookie: str | None, server_id) -> dict | int:
    """What the socket answers an open as ops: its first message, or the close code when it closes first."""
    async with connect(base, PATH, cookie) as ws:
        try:
            return await open_terminal(ws, server_id)
        except ConnectionClosed as closed:
            return closed.rcvd.code


async def test_nobody_without_connect_ssh_gets_a_shell(api, clock, socket_base, fake_server):
    group = await make_group("production")
    other = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        answers = {}

        async with signed_in(api, clock, "otto@example.com") as (user, browser):
            await add_grant(user.id, group.id, "operator", connect_ssh=False)
            answers["operator without the switch"] = await first_answer(
                socket_base, browser.cookies.get(COOKIE), server.id
            )
        async with signed_in(api, clock, "ada@example.com") as (user, browser):
            await add_grant(user.id, other.id, "admin")
            answers["admin of another group"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        async with signed_in(api, clock, "aude@example.com", "auditor") as (_, browser):
            answers["auditor"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        async with signed_in(api, clock, "nora@example.com") as (_, browser):
            answers["no role"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        async with signed_in(api, clock, "dina@example.com") as (user, browser):
            await add_grant(user.id, group.id, "operator", connect_ssh=True)
            disabled = await owner.post(f"/api/users/{user.id}/disable")
            assert disabled.status_code == 204, disabled.text
            answers["disabled person"] = await first_answer(socket_base, browser.cookies.get(COOKIE), server.id)
        answers["no cookie"] = await first_answer(socket_base, None, server.id)
        with pytest.raises(InvalidStatus) as foreign:
            async with connect(socket_base, PATH, owner.cookies.get(COOKIE), origin="http://evil.example"):
                pass

    assert answers == {
        "operator without the switch": {"type": "refused", "detail": "forbidden"},
        "admin of another group": {"type": "refused", "detail": "not_found"},
        "auditor": {"type": "refused", "detail": "forbidden"},
        "no role": {"type": "refused", "detail": "not_found"},
        "disabled person": 4401,
        "no cookie": 4401,
    }
    assert foreign.value.response.status_code == 403
    assert fake_server.sign_ins() == sign_ins
    assert await session_rows() == []


async def test_a_policy_refusal_opens_no_ssh_connection(api, clock, socket_base, fake_server):
    refusals = {
        "reason_required": SessionPolicy(require_reason=True),
        "second_factor_required": SessionPolicy(require_second_factor=True),
        "outside_allowed_hours": SessionPolicy(hours=WEEKENDS),
    }
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        servers = {}
        for refusal, policy in refusals.items():
            group = await make_group(refusal)
            await set_policy(group.id, policy)
            servers[refusal] = await terminal_server(owner, fake_server, group.id, name=refusal)
        sign_ins = fake_server.sign_ins()
        answers = {
            refusal: await first_answer(socket_base, owner.cookies.get(COOKIE), server.id)
            for refusal, server in servers.items()
        }

    assert answers == {refusal: {"type": "refused", "detail": refusal} for refusal in refusals}
    assert fake_server.sign_ins() == sign_ins
    assert await session_rows() == []


def key_lines() -> list[str]:
    """The base64 lines of the platform's private key file. Never printed: a failure names only how many leaked."""
    return [line for line in keys.key_path().read_text().splitlines() if KEY_LINE.match(line.strip())]


async def test_no_frame_or_event_carries_the_private_key(api, clock, socket_base, fake_server):
    lines = key_lines()
    assert lines, "the key file has no base64 lines"
    frames: list[str] = []
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            answer = await open_terminal(ws, server.id)
            frames.append(str(answer))
            assert answer == {"type": "accepted"}
            opened = await next_text(ws)
            frames.append(str(opened))
            assert opened["type"] == "opened"
            await ws.send(b"whoami\n")
            frames.append((await read_until(ws, b"\rops\r\n")).decode(errors="replace"))
            await ws.send(b"exit\n")
            async with asyncio.timeout(5):
                try:
                    while True:
                        message = await ws.recv()
                        frames.append(message if isinstance(message, str) else message.decode(errors="replace"))
                except ConnectionClosed as closed:
                    assert closed.rcvd.code == 1000

    assert any('"ended"' in frame for frame in frames)
    seen = "\n".join(frames + await audit_rows())
    leaked = sum(line.strip() in seen for line in lines)
    assert leaked == 0, f"{leaked} of the key's {len(lines)} base64 lines are in a frame or an event"


async def test_the_terminal_signs_in_only_as_a_listed_account(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        server = await terminal_server(owner, fake_server, group.id)
        sign_ins = fake_server.sign_ins()
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            answer = await open_terminal(ws, server.id, account="megoo")
            assert await close_code(ws) == 1000

    assert answer == {"type": "refused", "detail": "account_not_allowed"}
    assert fake_server.sign_ins() == sign_ins
    assert await session_rows() == []


async def test_the_code_of_one_group_does_not_open_another(api, clock, socket_base, fake_server):
    coded = await make_group("production")
    other = await make_group("finance")
    for group in (coded, other):
        await set_policy(group.id, SessionPolicy(require_second_factor=True))
    _, secret = await make_user(email=OWNER, platform_role="owner")
    async with other_client(api) as owner:
        await sign_in(owner, clock, secret, email=OWNER)
        in_coded = await terminal_server(owner, fake_server, coded.id, name="web-1")
        in_other = await terminal_server(owner, fake_server, other.id, name="ledger-1")
        code = {"code": code_for(secret, clock.now)}
        given = await owner.post(f"/api/server-groups/{coded.id}/second-factor", json=code)
        assert given.status_code == 200, given.text
        sign_ins = fake_server.sign_ins()

        refused = await first_answer(socket_base, owner.cookies.get(COOKIE), in_other.id)
        assert fake_server.sign_ins() == sign_ins
        async with connect(socket_base, PATH, owner.cookies.get(COOKIE)) as ws:
            accepted = await open_terminal(ws, in_coded.id)
            assert (await next_text(ws))["type"] == "opened"

    assert refused == {"type": "refused", "detail": "second_factor_required"}
    assert accepted == {"type": "accepted"}
