"""The platform connects to a server only with its pinned host key, and only app/ssh/client.py opens SSH connections.
A Windows server's RDP certificate is pinned the same way: only the candidate fetched is pinned, only by the group's
Admin or an Owner, and a changed certificate flags the server and refuses its desktops before guacd is reached."""

import ast
from pathlib import Path

import pytest
from auth_helpers import (
    actions,
    add_grant,
    certificate_line,
    events,
    make_group,
    make_server,
    signed_in,
)
from desktop_helpers import desktop_server, open_desktop
from remote_helpers import next_text, session_rows
from socket_helpers import close_code, connect, serving

from app.access.permissions import ALLOWED, GroupRole
from app.audit import verify_chain
from app.auth.sessions import COOKIE
from app.core.db import SessionLocal
from app.desktop import guac
from app.inventory.models import Server
from app.main import create_app
from app.ssh.hostkeys import fingerprint

APP = Path(__file__).resolve().parents[2] / "app"
CLIENT = APP / "ssh" / "client.py"
# What opens a connection to a server, or reaches one.
CONNECTING = frozenset(
    {
        "connect",
        "connect_reverse",
        "create_connection",
        "get_server_host_key",
        "get_server_auth_methods",
        "run_client",
        "scp",
        "connect_agent",
        "SSHClientConnection",
    }
)


def connecting_names(source: str) -> list[str]:
    """The asyncssh names in the source that open SSH connections: asyncssh.<name> and from asyncssh import <name>."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "asyncssh":
            if node.attr in CONNECTING:
                found.append(node.attr)
        elif isinstance(node, ast.ImportFrom) and node.module == "asyncssh":
            found.extend(alias.name for alias in node.names if alias.name in CONNECTING)
    return found


async def test_the_platform_connects_and_a_swapped_host_key_is_refused_and_audited(api, clock, fake_server):
    group = await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        body = {"name": "ssh-01", "address": fake_server.host, "group_id": str(group.id), "os": "linux"}
        registered = await client.post("/api/servers", json=body | {"port": fake_server.port})
        assert registered.status_code == 200, registered.text
        url = f"/api/servers/{registered.json()['id']}"
        fetched = await client.post(f"{url}/host-key/fetch")
        assert fetched.json()["fingerprint"] == fingerprint(fake_server.host_key())
        pinned = await client.put(f"{url}/host-key", json={"fingerprint": fetched.json()["fingerprint"]})
        assert pinned.status_code == 200, pinned.text
        works = await client.post(f"{url}/connection-test")
        assert (works.status_code, works.json()["ok"]) == (200, True)

        fake_server.swap_host_key()
        sign_ins = fake_server.sign_ins()
        refused = await client.post(f"{url}/connection-test")
        assert (refused.status_code, refused.json()["reason"]) == (200, "host_key_changed")
        assert fake_server.sign_ins() == sign_ins
        assert "server.host_key_mismatch" in await actions()

        presented = fingerprint(fake_server.host_key())
        accepted = await client.put(f"{url}/host-key", json={"fingerprint": presented, "reason": "reinstalled"})
        assert accepted.status_code == 200, accepted.text

    (replaced,) = await events("server.host_key_replaced")
    assert replaced.reason == "reinstalled"
    assert replaced.change["host_key_fingerprint"]["after"] == presented
    async with SessionLocal() as session:
        assert (await verify_chain(session)).ok


def test_only_app_ssh_client_opens_ssh_connections():
    hits = {path: names for path in APP.rglob("*.py") if (names := connecting_names(path.read_text()))}

    assert set(hits) == {CLIENT}, sorted(str(path.relative_to(APP)) for path in hits)


def test_the_check_finds_a_connect_in_a_sample():
    assert connecting_names("import asyncssh\nasync def f(): await asyncssh.connect('x')") == ["connect"]
    assert connecting_names("from asyncssh import connect") == ["connect"]
    assert connecting_names("import asyncssh\nkey = asyncssh.import_public_key('x')") == []


# A Windows server's RDP certificate.


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
def guacd_opens(monkeypatch) -> list[str]:
    """The protocol of every connection the backend opens through guacd."""
    opened: list[str] = []
    open_connection = guac.open_connection

    async def spied(protocol, params, size, **kwargs):
        opened.append(protocol)
        return await open_connection(protocol, params, size, **kwargs)

    monkeypatch.setattr(guac, "open_connection", spied)
    return opened


async def windows_server(group_id, fake_desktop) -> Server:
    return await make_server(group_id, "dc-1", address=fake_desktop.host, port=fake_desktop.rdp_port, os="windows")


async def test_a_certificate_is_pinned_only_as_the_candidate_fetched(api, clock, fake_desktop):
    group = await make_group("staging")
    server = await windows_server(group.id, fake_desktop)
    url = f"/api/servers/{server.id}"
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        unfetched = await client.put(f"{url}/host-key", json={"fingerprint": fingerprint(certificate_line())})
        fetched = await client.post(f"{url}/host-key/fetch")
        assert (fetched.status_code, fetched.json()["type"]) == (200, "x509"), fetched.text
        other = await client.put(f"{url}/host-key", json={"fingerprint": fingerprint(certificate_line())})
        async with SessionLocal() as db:
            unpinned = (await db.get(Server, server.id)).host_key
        pinned = await client.put(f"{url}/host-key", json={"fingerprint": fetched.json()["fingerprint"]})

    assert (unfetched.status_code, unfetched.json()) == (409, {"detail": "stale_host_key"})
    assert (other.status_code, other.json()) == (409, {"detail": "stale_host_key"})
    assert unpinned is None
    assert pinned.status_code == 200, pinned.text
    (event,) = await events("server.host_key_pinned")
    assert event.change["host_key_fingerprint"]["after"] == fetched.json()["fingerprint"]
    assert event.result_detail["type"] == "x509"


async def test_a_changed_certificate_flags_the_server_and_its_desktops_are_refused(api, clock, socket_base,
                                                                                   fake_desktop, guacd_opens):
    group = await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        server, account_id = await desktop_server(client, fake_desktop, group.id, "rdp")
        fake_desktop.swap_certificate()
        cookie = client.cookies.get(COOKIE)
        async with connect(socket_base, "/api/ws/desktop", cookie) as ws:
            assert await open_desktop(ws, server.id, account_id) == {"type": "accepted"}
            failed = await next_text(ws, timeout=40)
            assert await close_code(ws) == 1000
        async with connect(socket_base, "/api/ws/desktop", cookie) as ws:
            refused = await open_desktop(ws, server.id, account_id)
            assert await close_code(ws) == 1000

    assert failed == {"type": "failed", "detail": "host_key_changed"}
    assert refused == {"type": "refused", "detail": "host_key_changed"}
    assert guacd_opens == []
    async with SessionLocal() as db:
        flagged = await db.get(Server, server.id)
    assert flagged.host_key_changed_at is not None
    assert flagged.host_key_offered is not None and flagged.host_key_offered != flagged.host_key
    (mismatch,) = await events("server.host_key_mismatch")
    assert mismatch.target_id == str(server.id)
    assert mismatch.result_detail["presented_fingerprint"] == fingerprint(flagged.host_key_offered)
    assert await session_rows() == []
    async with SessionLocal() as session:
        assert (await verify_chain(session)).ok


async def test_only_the_groups_admin_or_an_owner_pins_a_certificate(api, clock, fake_desktop):
    group = await make_group("staging")
    other = await make_group("finance")
    server = await windows_server(group.id, fake_desktop)
    url = f"/api/servers/{server.id}"
    answers = {}
    async with signed_in(api, clock, "all@example.com") as (every, as_every):
        await add_grant(every.id, group.id, "operator", **{p.value: True for p in ALLOWED[GroupRole.OPERATOR]})
        answers["every switch"] = await fetch_and_pin(as_every, url)
    async with signed_in(api, clock, "aude@example.com", "auditor") as (_, as_auditor):
        answers["auditor"] = await fetch_and_pin(as_auditor, url)
    async with signed_in(api, clock, "fin@example.com") as (finance, as_finance):
        await add_grant(finance.id, other.id, "admin")
        answers["admin of another group"] = await fetch_and_pin(as_finance, url)
    async with SessionLocal() as db:
        untouched = await db.get(Server, server.id)
    unfetched = (untouched.host_key, untouched.host_key_offered)
    async with signed_in(api, clock, "ada@example.com") as (admin, as_admin):
        await add_grant(admin.id, group.id, "admin")
        answers["admin"] = await fetch_and_pin(as_admin, url)

    assert answers == {
        "every switch": (403, 403),
        "auditor": (403, 403),
        "admin of another group": (404, 404),
        "admin": (200, 200),
    }
    assert unfetched == (None, None)
    (fetched,) = await events("server.host_key_fetched")
    (pinned,) = await events("server.host_key_pinned")
    assert fetched.actor_id == pinned.actor_id == str(admin.id)


async def fetch_and_pin(client, url: str) -> tuple[int, int]:
    """Fetches the server's certificate and pins what the fetch returned (or any fingerprint when it was refused)."""
    fetched = await client.post(f"{url}/host-key/fetch")
    found = fetched.json().get("fingerprint") if fetched.status_code == 200 else None
    pinned = await client.put(f"{url}/host-key", json={"fingerprint": found or fingerprint(certificate_line())})
    return fetched.status_code, pinned.status_code
