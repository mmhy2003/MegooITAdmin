"""The canary suite (PRD §10.5, §16.1): a fresh canary of each kind is planted through the API, every column that
keeps one holds a sealed blob, and each place to look of canary.py finds a canary put there on purpose."""

import logging
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from auth_helpers import PASSWORD, code_for, make_group, make_user, other_client, signed_in
from canary import PLACES, Canary, Seen, assert_nowhere, fresh, ssh_canaries
from conftest import owner_session
from desktop_helpers import desktop_server
from remote_helpers import next_text, open_terminal, terminal_server
from socket_helpers import connect, serving
from sqlalchemy import text

from app.audit import Actor, Event
from app.audit.writer import record_alone
from app.auth.sessions import COOKIE
from app.core.config import get_settings
from app.core.valkey import valkey_client
from app.main import create_app
from app.vault.crypto import is_sealed_blob

pytestmark = pytest.mark.usefixtures("clean_alerts")

PLACE = {place.__name__: place for place in PLACES}


@dataclass(frozen=True)
class Stored:
    """Where one planted value is kept: the table, the column and the row."""

    table: str
    column: str
    row_id: object


@pytest.fixture
async def seen(api, caplog):
    """What the features answered, logged and published from here on, at DEBUG."""
    caplog.set_level(logging.DEBUG)
    found = Seen(caplog)
    found.watch(api)
    async with found.listening():
        yield found


async def plant_all(api, clock, seen: Seen, fake_server, fake_desktop) -> tuple[list[Canary], dict[str, Stored]]:
    """Plants through the API a canary desktop password, webhook URL, Telegram bot token and email password, enrols a
    second person's authenticator and opens a terminal for a recording key. Returns the canaries and where each kind is
    kept."""
    desktop = fresh("desktop")
    webhook = Canary("webhook", b"https://hooks.example.com/" + fresh("webhook").value)
    telegram = Canary("telegram", b"987654:" + fresh("telegram").value)
    email = fresh("email")
    stored: dict[str, Stored] = {}

    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        seen.watch(browser)
        group = await make_group("canaries")
        server, _ = await desktop_server(browser, fake_desktop, group.id, "rdp")
        account = {"username": "canary", "password": desktop.value.decode()}
        added = await browser.post(f"/api/servers/{server.id}/desktop-accounts", json=account)
        assert added.status_code == 201, added.text
        stored["desktop"] = Stored("server_desktop_accounts", "password", uuid.UUID(added.json()["id"]))

        for canary, body in (
            (webhook, {"name": "Hook", "kind": "webhook_json", "url": webhook.value.decode()}),
            (telegram, {"name": "Chat", "kind": "telegram", "bot_token": telegram.value.decode(), "chat_id": "-100"}),
        ):
            created = await browser.post("/api/notification-channels", json=body)
            assert created.status_code == 200, created.text
            stored[canary.kind] = Stored("notification_channels", "secret", uuid.UUID(created.json()["id"]))

        settings = {"enabled": True, "host": "mail.example.com", "port": 587, "security": "starttls",
                    "username": "alerts", "password": email.value.decode(), "from_address": "alerts@example.com"}
        saved = await browser.put("/api/notifications/email", json=settings)
        assert saved.status_code == 200, saved.text
        stored["email"] = Stored("notification_email", "password", 1)

        shell = await terminal_server(browser, fake_server, group.id)
        async with serving(create_app()) as base:
            async with connect(base, "/api/ws/terminal", browser.cookies.get(COOKIE)) as ws:
                assert await open_terminal(ws, shell.id) == {"type": "accepted"}
                assert (await next_text(ws, timeout=30))["type"] == "opened"
        async with owner_session() as session:
            session_id = await session.scalar(
                text("SELECT id FROM remote_sessions WHERE server_id = :s"), {"s": shell.id}
            )
        stored["recording"] = Stored("remote_sessions", "recording_key", session_id)

    ada, _ = await make_user(email="ada@example.com", name="Ada", enrolled=False, platform_role=None)
    async with other_client(api) as person:
        seen.watch(person)
        signed = await person.post("/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD})
        assert signed.json() == {"status": "enrolment_required"}
        started = await person.post("/api/auth/mfa/enrol", json={})
        assert started.status_code == 200, started.text
        seen.allow(started)
        secret = started.json()["secret"]
        confirmed = await person.post("/api/auth/mfa/enrol/confirm", json={"code": code_for(secret, clock.now)})
        assert confirmed.status_code == 200, confirmed.text
    stored["totp"] = Stored("users", "totp_secret", ada.id)

    return [desktop, webhook, telegram, email, Canary("totp", secret.encode())], stored


async def test_every_kind_is_stored_as_a_sealed_blob(api, clock, seen, fake_server, fake_desktop):
    _, stored = await plant_all(api, clock, seen, fake_server, fake_desktop)

    assert set(stored) == {"desktop", "webhook", "telegram", "email", "recording", "totp"}
    async with owner_session() as session:
        for kind, where in stored.items():
            blob = await session.scalar(
                text(f"SELECT {where.column} FROM {where.table} WHERE id = :id"), {"id": where.row_id}
            )
            assert is_sealed_blob(blob), kind


@dataclass(frozen=True)
class Bench:
    """What a planted leak needs: the app's client, the clock, what was seen and the test's request for clean-ups."""

    api: object
    clock: object
    seen: Seen
    request: pytest.FixtureRequest


async def _in_a_log_record(canary: Canary, bench: Bench) -> None:
    logging.getLogger("app.canary").debug("planted %s", canary.value.decode())


async def _in_an_audit_row(canary: Canary, bench: Bench) -> None:
    await record_alone(Event(action="server.created", actor=Actor.system("canary"), reason=canary.value.decode()))


async def _in_a_table_row(canary: Canary, bench: Bench) -> None:
    await make_group(canary.value.decode())


async def _in_an_answer(canary: Canary, bench: Bench) -> None:
    async with signed_in(bench.api, bench.clock, "owner@example.com", "owner") as (_, browser):
        bench.seen.watch(browser)
        created = await browser.post("/api/server-groups", json={"name": canary.value.decode()})
    assert created.status_code == 200, created.text


async def _in_a_valkey_message(canary: Canary, bench: Bench) -> None:
    client = valkey_client()
    try:
        await client.publish(f"canary:{uuid.uuid4().hex}", canary.value)
    finally:
        await client.aclose()


def _in_a_valkey_key(kind: str):
    async def put(canary: Canary, bench: Bench) -> None:
        key = f"canary:{uuid.uuid4().hex}"
        client = valkey_client()
        try:
            if kind == "string":
                await client.set(key, canary.value)
            elif kind == "list":
                await client.rpush(key, b"other", canary.value)
            elif kind == "hash":
                await client.hset(key, mapping={"field": canary.value})
            elif kind == "set":
                await client.sadd(key, canary.value)
            elif kind == "zset":
                await client.zadd(key, {canary.value: 1})
            else:
                await client.xadd(key, {"field": canary.value})
            await client.expire(key, 60)
        finally:
            await client.aclose()

    put.__name__ = f"_in_a_valkey_{kind}"
    return put


async def _in_the_old_key_folder(canary: Canary, bench: Bench) -> None:
    leftover = Path(get_settings().ssh_key_file).parent / "id_ed25519.leftover"
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_bytes(b"left behind")
    bench.request.addfinalizer(leftover.unlink)


LEAKS = [
    (_in_a_log_record, "log_records"),
    (_in_an_audit_row, "audit_events"),
    (_in_a_table_row, "tables"),
    (_in_an_answer, "api_answers"),
    (_in_a_valkey_message, "valkey"),
    *[(_in_a_valkey_key(kind), "valkey") for kind in ("string", "list", "hash", "set", "zset", "stream")],
    (_in_the_old_key_folder, "old_key_folder"),
]


@pytest.mark.parametrize(("leak", "place"), LEAKS, ids=[leak.__name__.removeprefix("_") for leak, _ in LEAKS])
async def test_the_places_find_a_planted_leak(api, clock, seen, request, leak, place):
    canary = fresh("leak")
    await assert_nowhere([canary], seen)

    await leak(canary, Bench(api, clock, seen, request))

    with pytest.raises(AssertionError):
        await assert_nowhere([canary], seen, places=[PLACE[place]])
    with pytest.raises(AssertionError):
        await assert_nowhere([canary], seen)


async def test_a_door_refusal_holding_a_canary_is_found(api, seen):
    canary = fresh("refusal")
    seen.door_refusals.append(("collector opens a desktop password", f'{{"detail": "{canary.value.decode()}"}}'))

    with pytest.raises(AssertionError):
        await assert_nowhere([canary], seen, places=[PLACE["door_refusals"]])


async def test_an_allowed_answer_is_not_searched(api, clock, seen):
    canary = fresh("allowed")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        seen.watch(browser)
        created = await browser.post("/api/server-groups", json={"name": canary.value.decode()})
    seen.allow(created)

    await assert_nowhere([canary], seen, places=[PLACE["api_answers"]])


async def test_the_platform_key_is_found_as_its_pem_lines_and_as_hex(api, seen, platform_ssh_key):
    canaries = ssh_canaries(platform_ssh_key.openssh)
    body = canaries[0].value
    logging.getLogger("app.canary").debug("key %s", platform_ssh_key.openssh.decode())

    assert [c.kind for c in canaries] == ["ssh-key", "ssh-key-hex"]
    assert b"\n" not in body and body in platform_ssh_key.openssh.replace(b"\n", b"")
    with pytest.raises(AssertionError):
        await assert_nowhere(canaries[:1], seen, places=[PLACE["log_records"]])
    logging.getLogger("app.canary").debug("hex %s", canaries[1].value.decode())
    with pytest.raises(AssertionError):
        await assert_nowhere(canaries[1:], seen, places=[PLACE["log_records"]])
