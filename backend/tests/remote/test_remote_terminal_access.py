from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

from auth_helpers import add_grant, audit_rows, code_for, make_group, make_server, make_user, other_client, sign_in
from sqlalchemy import update

from app.core.db import SessionLocal
from app.inventory.models import Server, ServerGroup

EMAIL = "ola@example.com"
# The clock fixture's time, 2026-11-23 12:00 UTC, is a Monday: 14:00 in Cairo and 21:00 in Tokyo.
CAIRO_OFFICE = {"days": [1, 2, 3, 4, 5], "from": "08:00", "to": "18:00", "time_zone": "Africa/Cairo"}
TOKYO_OFFICE = {"days": [1, 2, 3, 4, 5], "from": "08:00", "to": "18:00", "time_zone": "Asia/Tokyo"}


def url(server_id) -> str:
    return f"/api/servers/{server_id}/terminal-access"


@asynccontextmanager
async def operator(api, clock, *groups, connect_ssh: bool = True, platform_role: str | None = None):
    """A signed-in browser of an Operator in each group, and its plain TOTP secret."""
    user, secret = await make_user(email=EMAIL, name="ola", platform_role=platform_role)
    for group in groups:
        await add_grant(user.id, group.id, "operator", connect_ssh=connect_ssh)
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=EMAIL)
        yield secret, client


async def set_accounts(server_id, accounts: list[str]) -> None:
    async with SessionLocal() as db:
        settings = {"username": "megoo", "terminal_accounts": accounts}
        await db.execute(update(Server).where(Server.id == server_id).values(connection_settings=settings))
        await db.commit()


async def set_policy(group_id, **values) -> None:
    async with SessionLocal() as db:
        await db.execute(update(ServerGroup).where(ServerGroup.id == group_id).values(**values))
        await db.commit()


async def test_an_operator_with_connect_ssh_gets_what_a_terminal_needs(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    await set_accounts(server.id, ["deploy", "ops"])
    await set_policy(
        group.id,
        session_require_reason=True,
        session_require_second_factor=True,
        session_hours=CAIRO_OFFICE,
        session_idle_minutes=30,
    )
    async with operator(api, clock, group) as (_, client):
        response = await client.get(url(server.id))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "accounts": ["deploy", "ops"],
        "require_reason": True,
        "require_second_factor": True,
        "second_factor_fresh_until": None,
        "hours": CAIRO_OFFICE,
        "hours_allow_now": True,
        "local_time": "14:00",
        "idle_minutes": 30,
    }


async def test_a_server_without_accounts_nor_hours_has_the_default_policy(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with operator(api, clock, group) as (_, client):
        response = await client.get(url(server.id))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "accounts": [],
        "require_reason": False,
        "require_second_factor": False,
        "second_factor_fresh_until": None,
        "hours": None,
        "hours_allow_now": True,
        "local_time": None,
        "idle_minutes": 15,
    }


async def test_hours_that_exclude_now_say_so_with_the_local_time(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    await set_policy(group.id, session_hours=TOKYO_OFFICE)
    async with operator(api, clock, group) as (_, client):
        response = await client.get(url(server.id))

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["hours_allow_now"], body["local_time"]) == (False, "21:00")


async def test_the_second_factor_is_fresh_after_a_right_code(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    await set_policy(group.id, session_require_second_factor=True)
    async with operator(api, clock, group) as (secret, client):
        before = await client.get(url(server.id))
        code = {"code": code_for(secret, clock.now)}
        given = await client.post(f"/api/server-groups/{group.id}/second-factor", json=code)
        after = await client.get(url(server.id))

    assert before.json()["second_factor_fresh_until"] is None
    assert given.status_code == 200, given.text
    assert after.json()["second_factor_fresh_until"] == given.json()["fresh_until"]
    assert given.json()["fresh_until"] == (clock.now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")


async def test_a_windows_server_is_not_an_ssh_server(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "dc-1", os="windows", port=3389)
    async with operator(api, clock, group) as (_, client):
        response = await client.get(url(server.id))

    assert (response.status_code, response.json()) == (409, {"detail": "not_an_ssh_server"})


async def test_without_connect_ssh_the_answer_is_403(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    async with operator(api, clock, group, connect_ssh=False) as (_, client):
        response = await client.get(url(server.id))

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})


async def test_an_auditor_gets_403(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    async with operator(api, clock, platform_role="auditor") as (_, client):
        response = await client.get(url(server.id))

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})


async def test_a_hidden_group_and_an_unknown_server_are_404(api, clock):
    group = await make_group("production")
    hidden = await make_group("finance")
    server = await make_server(hidden.id, "ledger-1")
    async with operator(api, clock, group) as (_, client):
        in_hidden = await client.get(url(server.id))
        unknown = await client.get(url(uuid4()))

    assert (in_hidden.status_code, in_hidden.json()) == (404, {"detail": "not_found"})
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "not_found"})


async def test_reading_the_access_records_no_event(api, clock):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    async with operator(api, clock, group) as (_, client):
        before = await audit_rows()
        response = await client.get(url(server.id))
        after = await audit_rows()

    assert response.status_code == 200, response.text
    assert after == before
