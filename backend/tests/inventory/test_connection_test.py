import pytest
from auth_helpers import add_grant, events, make_group, make_server, pin_host_key, signed_in
from sqlalchemy import select
from vault_door_helpers import BACKEND_TOKEN

from app.audit import Actor
from app.auth.service import actor_of
from app.core.db import SessionLocal
from app.inventory.connection import _checks, _reason
from app.inventory.models import Server
from app.ssh.client import HostKeyChanged, Setup, account_of
from app.ssh.hostkeys import fingerprint
from app.vault.door import VaultDoor, use_door

OWNER = "owner@example.com"
ADMIN = "ada@example.com"
OPERATOR = "otto@example.com"
AUDITOR = "aude@example.com"
CHECKS = (
    "host_key",
    "platform_key",
    "not_root",
    "not_in_docker_group",
    "in_log_groups",
    "sudo_checker",
    "sudo_limited",
    "command_account",
)
P, F, N = "passed", "failed", "not_run"


def checks(*statuses: str) -> list[dict]:
    return [{"name": name, "status": status} for name, status in zip(CHECKS, statuses, strict=True)]


async def ssh_server(fake_server, group_name: str = "staging", name: str = "ssh-01", **fields) -> Server:
    group = await make_group(group_name)
    return await make_server(group.id, name, address=fake_server.host, port=fake_server.port, **fields)


async def test_the_test_passes_as_megoo(api, clock, fake_server):
    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (owner, client):
        await pin_host_key(client, server.id)
        response = await client.post(f"/api/servers/{server.id}/connection-test")

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "reason": None, "checks": checks(*[P] * 7, N)}
    (tested,) = await events("server.connection_tested")
    assert (tested.actor_id, tested.result, tested.mfa) == (str(owner.id), "success", True)
    assert (tested.target_type, tested.target_id, tested.target_name) == ("server", str(server.id), "ssh-01")
    assert tested.context == {"server_group_id": str(server.server_group_id)}
    assert tested.result_detail == {
        "username": "megoo",
        "address": fake_server.host,
        "port": fake_server.port,
        "reason": None,
        "checks": dict.fromkeys(CHECKS, "passed") | {"command_account": "not_run"},
        "command_account": None,
    }
    assert await events("server.host_key_mismatch") == []


async def connection_test_with_command_account(api, clock, fake_server, account: str):
    """Pins the fake server's key, sets its command account, then tests the connection."""
    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        await pin_host_key(client, server.id)
        settings = {"connection_settings": {"username": "megoo", "command_account": account}}
        patched = await client.patch(f"/api/servers/{server.id}", json=settings)
        assert patched.status_code == 200, patched.text
        return await client.post(f"/api/servers/{server.id}/connection-test")


async def test_the_command_account_passes_when_it_signs_in_with_the_commands_key_and_has_sudo(api, clock, fake_server):
    response = await connection_test_with_command_account(api, clock, fake_server, "megoo-run")

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "reason": None, "checks": checks(*[P] * 8)}
    (tested,) = await events("server.connection_tested")
    assert tested.result == "success"
    assert tested.result_detail["checks"]["command_account"] == "passed"
    assert tested.result_detail["command_account"] == {"username": "megoo-run", "reason": None}


async def test_a_command_account_that_refuses_the_commands_key_fails_the_test(api, clock, fake_server):
    # ops signs in with the platform's key only, so the commands key is refused.
    response = await connection_test_with_command_account(api, clock, fake_server, "ops")

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": False, "reason": "command_account_failed", "checks": checks(*[P] * 7, F)}
    (tested,) = await events("server.connection_tested")
    assert (tested.result, tested.result_detail["reason"]) == ("failure", "command_account_failed")
    assert tested.result_detail["command_account"] == {"username": "ops", "reason": "key_refused"}


async def test_an_earlier_failure_keeps_its_reason_with_a_command_account(api, clock, fake_server):
    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        await pin_host_key(client, server.id)
        settings = {"connection_settings": {"username": "megoo-wide", "command_account": "megoo-run"}}
        patched = await client.patch(f"/api/servers/{server.id}", json=settings)
        assert patched.status_code == 200, patched.text
        response = await client.post(f"/api/servers/{server.id}/connection-test")

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": False, "reason": "sudo_too_wide", "checks": checks(*[P] * 6, F, P)}


async def connection_test_as(api, clock, fake_server, username: str):
    """Pins the fake server's key, then tests the connection as `username`."""
    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        await pin_host_key(client, server.id)
        if username != "megoo":
            settings = {"connection_settings": {"username": username}}
            patched = await client.patch(f"/api/servers/{server.id}", json=settings)
            assert patched.status_code == 200, patched.text
        return await client.post(f"/api/servers/{server.id}/connection-test")


@pytest.mark.parametrize(
    ("username", "reason", "statuses"),
    [
        ("megoo-docker", "account_in_docker_group", (P, P, P, F, F, F, N, N)),
        ("megoo-root", "account_is_root", (P, P, F, P, F, P, F, N)),
        ("megoo-nologs", "account_not_in_log_groups", (P, P, P, P, F, P, P, N)),
        ("megoo-nosudo", "sudo_checker_missing", (P, P, P, P, P, F, N, N)),
        ("megoo-wide", "sudo_too_wide", (P, P, P, P, P, P, F, N)),
    ],
)
async def test_the_wrong_accounts_fail(api, clock, fake_server, username, reason, statuses):
    response = await connection_test_as(api, clock, fake_server, username)

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": False, "reason": reason, "checks": checks(*statuses)}
    (tested,) = await events("server.connection_tested")
    assert tested.result == "failure"
    assert tested.result_detail["username"] == username
    assert tested.result_detail["reason"] == reason
    assert tested.result_detail["checks"] == dict(zip(CHECKS, statuses, strict=True))


async def test_an_older_megoo_ctl_fails_the_checker(api, clock, fake_server, monkeypatch):
    monkeypatch.setattr("app.inventory.connection.ctl_version", lambda: 3)
    response = await connection_test_as(api, clock, fake_server, "megoo")

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": False, "reason": "sudo_checker_missing", "checks": checks(P, P, P, P, P, F, P, N)}


ROOM = (1000, ["adm", "systemd-journal"])


@pytest.mark.parametrize(
    ("account", "setup", "reason"),
    [
        ((0, ["docker"]), Setup(None, False), "account_is_root"),
        ((1000, ["docker"]), Setup(None, None), "account_in_docker_group"),
        ((1000, ["adm"]), Setup(None, False), "account_not_in_log_groups"),
        (ROOM, Setup(None, False), "sudo_checker_missing"),
        (ROOM, Setup(1, False), "sudo_too_wide"),
        (ROOM, Setup(1, None), "account_check_failed"),
        (ROOM, Setup(1, True), None),
    ],
)
def test_the_reason_order(account, setup, reason):
    assert _reason(account, setup, bundled=1) == reason


def test_an_unreadable_list_is_not_checked():
    limited = next(check for check in _checks(None, ROOM, Setup(1, None)) if check.name == "sudo_limited")
    assert limited.status == N
    assert _reason(ROOM, Setup(1, None), bundled=1) == "account_check_failed"


async def test_with_the_vault_door_down_the_test_answers_vault_unavailable(api, clock, fake_server, no_held_key):
    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        await pin_host_key(client, server.id)
        use_door(VaultDoor("http://127.0.0.1:1", BACKEND_TOKEN))  # nothing listens there
        sign_ins = fake_server.sign_ins()
        response = await client.post(f"/api/servers/{server.id}/connection-test")

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": False, "reason": "vault_unavailable", "checks": checks(*[N] * 8)}
    assert fake_server.sign_ins() == sign_ins
    (tested,) = await events("server.connection_tested")
    assert (tested.result, tested.result_detail["reason"]) == ("failure", "vault_unavailable")


async def test_409_before_a_key_is_pinned(api, clock, fake_server):
    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(f"/api/servers/{server.id}/connection-test")

    assert (response.status_code, response.json()) == (409, {"detail": "host_key_not_pinned"})
    assert await events("server.connection_tested") == []


async def test_a_swapped_key_is_refused_flagged_and_blocks_the_next_test(api, clock, fake_server):
    server = await ssh_server(fake_server)
    url = f"/api/servers/{server.id}/connection-test"
    async with signed_in(api, clock, OWNER, "owner") as (owner, client):
        pinned = await pin_host_key(client, server.id)
        fake_server.swap_host_key()
        sign_ins = fake_server.sign_ins()
        response = await client.post(url)
        assert fake_server.sign_ins() == sign_ins
        after = (await client.get(f"/api/servers/{server.id}")).json()
        blocked = await client.post(url)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": False,
        "reason": "host_key_changed",
        "checks": checks(F, *[N] * 7),
    }
    presented = fingerprint(fake_server.host_key())
    assert after["host_key_state"] == "changed"
    assert after["host_key_changed_at"] is not None
    assert after["host_key_fingerprint"] == pinned["host_key_fingerprint"]
    assert after["host_key_offered"]["fingerprint"] == presented
    assert (blocked.status_code, blocked.json()) == (409, {"detail": "host_key_changed"})

    (mismatch,) = await events("server.host_key_mismatch")
    assert (mismatch.actor_id, mismatch.result) == (str(owner.id), "failure")
    assert (mismatch.target_type, mismatch.target_id) == ("server", str(server.id))
    assert mismatch.context == {"server_group_id": str(server.server_group_id)}
    assert mismatch.result_detail == {
        "pinned_fingerprint": pinned["host_key_fingerprint"],
        "presented_fingerprint": presented,
        "address": fake_server.host,
        "port": fake_server.port,
    }
    (tested,) = await events("server.connection_tested")
    assert tested.result == "failure"
    assert tested.result_detail["reason"] == "host_key_changed"


async def test_the_mismatch_survives_the_callers_rollback(api, clock, fake_server):
    from app.inventory.connection import open_connection

    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        await pin_host_key(client, server.id)

    async with SessionLocal() as session:
        loaded = await session.scalar(select(Server).where(Server.id == server.id))
        fake_server.swap_host_key()
        with pytest.raises(HostKeyChanged):
            async with open_connection(loaded, actor=Actor.system("test"), source=None):
                pass
        await session.rollback()

    async with SessionLocal() as session:
        row = await session.scalar(select(Server).where(Server.id == server.id))
    assert row.host_key_changed_at is not None
    assert row.host_key_offered == fake_server.host_key()
    (mismatch,) = await events("server.host_key_mismatch")
    assert (mismatch.actor_type, mismatch.actor_name) == ("system", "test")


async def test_open_connection_signs_in_as_another_account(api, clock, fake_server):
    from app.inventory.connection import open_connection

    server = await ssh_server(fake_server)
    async with signed_in(api, clock, OWNER, "owner") as (owner, client):
        await pin_host_key(client, server.id)

    async with SessionLocal() as session:
        loaded = await session.scalar(select(Server).where(Server.id == server.id))
    assert loaded.connection_settings["username"] == "megoo"
    async with open_connection(loaded, actor=actor_of(owner), source=None, username="ops") as conn:
        uid, _ = await account_of(conn)

    assert uid == int(fake_server.exec("id", "-u", "ops").stdout)


async def test_an_operator_with_connect_ssh_tests_and_the_others_cannot(api, clock, fake_server):
    staging = await make_group("staging")
    server = await ssh_server(fake_server, "production")
    production_id = server.server_group_id
    url = f"/api/servers/{server.id}/connection-test"
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner),
        signed_in(api, clock, OPERATOR) as (otto, operator),
        signed_in(api, clock, "olga@example.com") as (olga, no_ssh),
        signed_in(api, clock, AUDITOR, "auditor") as (_, auditor),
        signed_in(api, clock, ADMIN) as (ada, staging_admin),
    ):
        await pin_host_key(owner, server.id)
        await add_grant(otto.id, production_id, "operator", connect_ssh=True)
        await add_grant(olga.id, production_id, "operator", connect_ssh=False)
        await add_grant(ada.id, staging.id, "admin")
        tested = await operator.post(url)
        forbidden = await no_ssh.post(url)
        audited = await auditor.post(url)
        hidden = await staging_admin.post(url)

    assert (tested.status_code, tested.json()["ok"]) == (200, True)
    assert (forbidden.status_code, forbidden.json()) == (403, {"detail": "forbidden"})
    assert (audited.status_code, audited.json()) == (403, {"detail": "forbidden"})
    assert (hidden.status_code, hidden.json()) == (404, {"detail": "not_found"})
    (event,) = await events("server.connection_tested")
    assert event.actor_id == str(otto.id)


async def test_a_windows_server_answers_409_not_an_ssh_server(api, clock, fake_server):
    server = await ssh_server(fake_server, os="windows")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(f"/api/servers/{server.id}/connection-test")

    assert (response.status_code, response.json()) == (409, {"detail": "not_an_ssh_server"})
    assert await events("server.connection_tested") == []
