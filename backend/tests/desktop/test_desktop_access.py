"""Who may open a desktop: the first refusal of an attempt, in a fixed order, and what the connect dialog reads from
GET /api/servers/{server_id}/desktop-access."""

from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from auth_helpers import add_grant, audit_rows, certificate_line, events, make_group, make_server, signed_in
from sqlalchemy import update

from app.core.db import SessionLocal
from app.desktop.access import first_desktop_refusal
from app.desktop.models import DesktopAccount
from app.inventory.models import Server, ServerGroup
from app.remote.policy import SessionHours, SessionPolicy

# 2026-11-02 is a Monday.
MONDAY, SATURDAY = 2, 7
CERTIFICATE = certificate_line()
HOURS = {"days": [1, 2, 3, 4, 5], "from": "08:00", "to": "18:00", "time_zone": "Africa/Cairo"}
STRICT = SessionPolicy(require_reason=True, require_second_factor=True, hours=SessionHours.model_validate(HOURS))


def at(day: int, hour: int, zone: str = "Africa/Cairo") -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=ZoneInfo(zone))


def server(**fields) -> Server:
    """A Windows server with a pinned certificate, with `fields` changed."""
    body = {
        "id": uuid4(),
        "server_group_id": uuid4(),
        "name": "win-01",
        "address": "10.0.0.2",
        "port": 3389,
        "os": "windows",
        "host_key": CERTIFICATE,
        "host_key_pinned_at": at(MONDAY, 0),
        "host_key_changed_at": None,
        "connection_settings": {},
    }
    return Server(**(body | fields))


def account_of(target: Server) -> DesktopAccount:
    return DesktopAccount(id=uuid4(), server_id=target.id, username="desk", domain=None, password=b"sealed")


def attempt(**fields) -> str | None:
    """The first refusal of an RDP attempt that passes every check, with `fields` changed. A server given without an
    account gets an account of its own."""
    target = fields.pop("server", None) or server()
    body = {
        "server": target,
        "protocol": "rdp",
        "account_count": 1,
        "account": account_of(target),
        "open_count": 0,
        "max_open": 10,
        "policy": STRICT,
        "reason": "ticket 42",
        "fresh": True,
        "now": at(MONDAY, 10),
    }
    return first_desktop_refusal(**(body | fields))


# first_desktop_refusal


def test_an_attempt_that_passes_every_check_is_not_refused():
    assert attempt() is None


def test_a_relaxed_policy_needs_no_reason_code_nor_hours():
    assert attempt(policy=SessionPolicy(), reason=None, fresh=False, now=at(SATURDAY, 3)) is None


@pytest.mark.parametrize(
    ("fields", "refusal"),
    [
        ({"protocol": None}, "desktop_off"),
        ({"account_count": 0}, "desktop_off"),
        ({"server": server(host_key=None, host_key_pinned_at=None)}, "host_key_not_pinned"),
        ({"server": server(host_key="ssh-ed25519 AAAA")}, "host_key_not_pinned"),
        ({"server": server(host_key_changed_at=at(MONDAY, 1))}, "host_key_changed"),
        ({"account": None}, "account_not_allowed"),
        ({"account": account_of(server())}, "account_not_allowed"),
        ({"open_count": 10}, "too_many_sessions"),
        ({"now": at(SATURDAY, 12)}, "outside_allowed_hours"),
        ({"reason": None}, "reason_required"),
        ({"reason": "   "}, "reason_required"),
        ({"fresh": False}, "second_factor_required"),
    ],
)
def test_each_refusal_is_named(fields, refusal):
    assert attempt(**fields) == refusal


def test_an_open_count_under_the_limit_passes():
    assert attempt(open_count=9) is None


def test_when_several_checks_fail_the_first_in_order_is_named():
    late = {"reason": None, "fresh": False, "now": at(SATURDAY, 12)}
    unpinned = server(host_key=None, host_key_pinned_at=None)

    assert attempt(**late) == "outside_allowed_hours"
    assert attempt(**late, open_count=10) == "too_many_sessions"
    assert attempt(**late, open_count=10, account=None) == "account_not_allowed"
    assert attempt(**late, open_count=10, account=None, server=server(host_key_changed_at=at(MONDAY, 1))) == (
        "host_key_changed"
    )
    assert attempt(server=unpinned, account=account_of(unpinned), open_count=10) == "host_key_not_pinned"
    assert attempt(**late, open_count=10, account=None, server=unpinned, account_count=0) == "desktop_off"


def test_vnc_skips_the_certificate_checks():
    linux = server(os="linux", port=22, host_key="ssh-ed25519 AAAA", host_key_changed_at=at(MONDAY, 1))
    unpinned = server(os="linux", port=22, host_key=None, host_key_pinned_at=None)

    assert attempt(server=linux, protocol="vnc") is None
    assert attempt(server=unpinned, protocol="vnc") is None


# GET /api/servers/{server_id}/desktop-access

OWNER = "owner@example.com"
OPERATOR = "otto@example.com"
CANARY = "Canary-Desk-Pass-7"


def url(server_id) -> str:
    return f"/api/servers/{server_id}/desktop-access"


async def add_accounts(api, clock, server_id, *bodies: dict) -> list[dict]:
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        added = [await owner.post(f"/api/servers/{server_id}/desktop-accounts", json=body) for body in bodies]
    assert all(response.status_code == 201 for response in added), [response.text for response in added]
    return [response.json() for response in added]


async def set_vnc_port(server_id, port: int) -> None:
    async with SessionLocal() as db:
        settings = {"username": "megoo", "vnc_port": port}
        await db.execute(update(Server).where(Server.id == server_id).values(connection_settings=settings))
        await db.commit()


async def set_policy(group_id, **values) -> None:
    async with SessionLocal() as db:
        await db.execute(update(ServerGroup).where(ServerGroup.id == group_id).values(**values))
        await db.commit()


async def test_an_operator_with_connect_desktop_reads_what_an_rdp_desktop_needs(api, clock):
    group = await make_group("production")
    win = await make_server(group.id, "win-01", os="windows", port=3389)
    first, second = await add_accounts(
        api,
        clock,
        win.id,
        {"username": "Administrator", "domain": "CORP", "password": CANARY},
        {"username": "desk", "password": CANARY},
    )
    await set_policy(
        group.id,
        session_require_reason=True,
        session_require_second_factor=True,
        session_hours=HOURS,
        session_idle_minutes=30,
        session_desktop_clipboard=True,
        session_desktop_drive=True,
    )
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, group.id, "operator", connect_ssh=False)
        response = await client.get(url(win.id))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "protocol": "rdp",
        "accounts": [
            {"id": first["id"], "label": "CORP\\Administrator"},
            {"id": second["id"], "label": "desk"},
        ],
        "require_reason": True,
        "require_second_factor": True,
        "second_factor_fresh_until": None,
        "hours": HOURS,
        # The clock fixture's time, a Monday about noon UTC, is two hours later in Cairo.
        "hours_allow_now": True,
        "local_time": clock.now.astimezone(ZoneInfo("Africa/Cairo")).strftime("%H:%M"),
        "idle_minutes": 30,
        "clipboard": True,
        "drive": True,
    }
    assert CANARY not in response.text
    assert "password" not in response.text


async def test_a_linux_server_with_a_vnc_port_offers_vnc_without_a_drive(api, clock):
    group = await make_group("production")
    linux = await make_server(group.id, "web-1")
    await set_vnc_port(linux.id, 5900)
    (account,) = await add_accounts(api, clock, linux.id, {"password": CANARY})
    await set_policy(group.id, session_desktop_clipboard=False, session_desktop_drive=True)
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, group.id, "operator")
        response = await client.get(url(linux.id))

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["protocol"], body["accounts"]) == ("vnc", [{"id": account["id"], "label": "VNC password"}])
    assert (body["clipboard"], body["drive"]) == (False, False)
    assert (body["require_reason"], body["hours"], body["hours_allow_now"], body["local_time"]) == (
        False,
        None,
        True,
        None,
    )
    assert CANARY not in response.text


async def test_a_linux_server_without_a_vnc_port_has_no_desktop(api, clock):
    group = await make_group("production")
    linux = await make_server(group.id, "web-1")
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, group.id, "operator")
        response = await client.get(url(linux.id))

    assert (response.status_code, response.json()) == (409, {"detail": "desktop_off"})


async def test_without_connect_desktop_the_answer_is_403_and_access_denied(api, clock):
    group = await make_group("production")
    win = await make_server(group.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, group.id, "operator", connect_rdp=False)
        response = await client.get(url(win.id))

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    (denied,) = await events("access.denied")
    assert (denied.actor_id, denied.result_detail["required"]) == (str(otto.id), "connect_rdp")


async def test_an_unknown_server_is_404(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, group.id, "operator")
        response = await client.get(url(uuid4()))

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_reading_the_access_records_no_event(api, clock):
    group = await make_group("production")
    win = await make_server(group.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, group.id, "operator")
        before = await audit_rows()
        response = await client.get(url(win.id))
        after = await audit_rows()

    assert response.status_code == 200, response.text
    assert after == before
