"""Only the person whose terminal it is uses its files, from the sign-in that opened it, while they still hold Connect
SSH and the group allows file transfer. Every other caller is an access.denied event."""

import asyncio
from uuid import uuid4

import pytest
from auth_helpers import add_grant, events, make_group, make_user, other_client, sign_in, signed_in
from files_helpers import PATH, files_terminal, files_url, opened_terminal
from remote_helpers import set_policy, terminal_server
from socket_helpers import connect, serving
from sqlalchemy import delete

from app.access.models import RoleGrant
from app.auth.sessions import COOKIE
from app.core.db import SessionLocal
from app.main import create_app
from app.remote import live
from app.remote.policy import SessionPolicy

MIB = 1024 * 1024


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


async def assert_denied(answer, status: int, detail: str, required: str) -> None:
    assert (answer.status_code, answer.json()) == (status, {"detail": detail})
    (denied,) = await events("access.denied")
    assert denied.result_detail["required"] == required


async def test_the_owner_of_the_session_lists_its_home(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        answer = await browser.get(files_url(session_id))
    assert answer.status_code == 200, answer.text
    assert answer.json()["path"] == "/home/ops"
    assert answer.json()["max_bytes"] == 1024 * MIB
    assert await events("access.denied") == []


async def test_another_person_with_connect_ssh_gets_404_and_access_denied(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, _, _, session_id, server):
        async with signed_in(api, clock, "otto@example.com") as (otto, as_otto):
            await add_grant(otto.id, server.server_group_id, "operator", connect_ssh=True)
            answer = await as_otto.get(files_url(session_id))
        await assert_denied(answer, 404, "not_found", "own_session")


@pytest.mark.parametrize("role", ["owner", "auditor"])
async def test_an_owner_or_an_auditor_watching_gets_404(api, clock, socket_base, fake_server, role):
    async with files_terminal(api, clock, socket_base, fake_server, "ada@example.com", None) as (_, _, _, sid, _):
        async with signed_in(api, clock, f"{role}@example.com", role) as (_, browser):
            watcher = live.get(sid).add_watcher()
            answer = await browser.get(files_url(sid))
            live.get(sid).remove_watcher(watcher)
        await assert_denied(answer, 404, "not_found", "own_session")


async def test_the_same_person_from_another_sign_in_gets_404(api, clock, socket_base, fake_server):
    group = await make_group("staging")
    await set_policy(group.id, SessionPolicy(file_transfer=True))
    _, secret = await make_user()
    async with other_client(api) as first, other_client(api) as second:
        await sign_in(first, clock, secret)
        await sign_in(second, clock, secret)
        server = await terminal_server(first, fake_server, group.id)
        async with connect(socket_base, PATH, first.cookies.get(COOKIE)) as ws:
            session_id = await opened_terminal(ws, server.id)
            assert (await first.get(files_url(session_id))).status_code == 200
            answer = await second.get(files_url(session_id))
    await assert_denied(answer, 404, "not_found", "own_session")


async def test_without_connect_ssh_now_403_forbidden(api, clock, socket_base, fake_server):
    terminal = files_terminal(api, clock, socket_base, fake_server, "ada@example.com", None)
    async with terminal as (user, browser, _, session_id, _):
        async with SessionLocal() as db:
            await db.execute(delete(RoleGrant).where(RoleGrant.user_id == user.id))
            await db.commit()
        answer = await browser.get(files_url(session_id))
    await assert_denied(answer, 403, "forbidden", "connect_ssh")


async def test_switch_off_now_403_file_transfer_off(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, server):
        await set_policy(server.server_group_id, SessionPolicy(file_transfer=False))
        answer = await browser.get(files_url(session_id))
    await assert_denied(answer, 403, "file_transfer_off", "file_transfer")


async def test_an_ended_session_of_the_caller_is_409_not_live_without_event(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, ws, session_id, _):
        live_session = live.get(session_id)
        await ws.close()
        await asyncio.wait_for(live_session.closed.wait(), 10)
        answer = await browser.get(files_url(session_id))
    assert (answer.status_code, answer.json()) == (409, {"detail": "not_live"})
    assert await events("access.denied") == []


async def test_a_desktop_is_409_not_a_terminal_without_event(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        live.get(session_id).protocol = "rdp"
        answer = await browser.get(files_url(session_id))
    assert (answer.status_code, answer.json()) == (409, {"detail": "not_a_terminal"})
    assert await events("access.denied") == []


async def test_an_unknown_session_is_404(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        answer = await browser.get(files_url(uuid4()))
    await assert_denied(answer, 404, "not_found", "own_session")
