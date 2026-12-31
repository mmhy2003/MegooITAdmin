"""The vault door (MITA-44): each caller's token tells the executor who asks, a fixed list says what it may ask, and
an opening is recorded in vault_openings and committed before the blob is opened. Every answer carries
Cache-Control: no-store, and no log record holds a value."""

import asyncio
import base64
import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from urllib.parse import quote

import asyncssh
import pyotp
import pytest
from alerts_helpers import make_channel
from auth_helpers import make_group, make_server, make_user
from conftest import owner_session
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from executor_helpers import stored_secret
from security.test_secret_leak import assert_no_form
from sqlalchemy import func, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request
from vault_door_helpers import (
    AGENT_TOKEN,
    BACKEND_TOKEN,
    COLLECTOR_TOKEN,
    GATEWAY_TOKEN,
    INDEXER_TOKEN,
    LOGS_TOKEN,
    RELAY_TOKEN,
    vault_app,
    vault_client,
    vault_settings,
)

from app.agents.models import AgentProfile
from app.audit import manifest
from app.desktop.models import DesktopAccount
from app.executor import openings
from app.executor.openings import OpeningFailed, Openings
from app.executor.vault_door import create_vault_app
from app.remote.models import RemoteSession
from app.vault import export_key, keys, platform_key, sealing
from app.vault.crypto import generate_master_key
from app.vault.models import AuditExportKey

SSH_KEY = "/internal/openings/ssh-key"
TOKENS = {"backend": BACKEND_TOKEN, "collector": COLLECTOR_TOKEN, "logs": LOGS_TOKEN}


@pytest.fixture
async def no_platform_key(database_at_head):
    async with owner_session() as session:
        await session.execute(text("DELETE FROM platform_ssh_keys"))
        await session.commit()


@pytest.fixture
async def stored_key(executor, executor_sessions, no_platform_key, tmp_path) -> tuple[bytes, str]:
    """A platform key made as at a fresh install's start: its private OpenSSH bytes and public line."""
    master_key = keys.load_key_file()
    await platform_key.ensure(executor_sessions, master_key, tmp_path / "missing")
    async with executor_sessions() as session:
        return await platform_key.open_key(session, master_key)


@pytest.fixture
async def door(executor, executor_sessions):
    async with vault_client(vault_app(executor_sessions)) as client:
        yield client


def bearer(token: str = BACKEND_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def opening_rows() -> list:
    async with owner_session() as session:
        return list(await session.execute(text("SELECT kind, target_id, caller FROM vault_openings")))


async def denied_rows() -> list:
    async with owner_session() as session:
        rows = await session.execute(
            text(
                "SELECT result, host(source_ip) AS ip, result_detail FROM audit_log"
                " WHERE action = 'vault.access_denied' ORDER BY seq"
            )
        )
        return list(rows)


@pytest.fixture(autouse=True)
async def no_openings(database_at_head):
    async with owner_session() as session:
        await session.execute(text("DELETE FROM vault_openings"))
        await session.commit()


@pytest.mark.parametrize("caller", list(TOKENS))
async def test_each_caller_opens_the_ssh_key(door, stored_key, caller):
    private, public_line = stored_key

    response = await door.post(SSH_KEY, headers=bearer(TOKENS[caller]))

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"private_key": private.decode(), "public_key": public_line}
    assert asyncssh.import_private_key(response.json()["private_key"]) is not None
    assert [tuple(row) for row in await opening_rows()] == [("ssh-key", None, caller)]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {BACKEND_TOKEN}"},
        {"Authorization": f"Bearer {BACKEND_TOKEN} "},
    ],
    ids=["missing", "wrong", "basic", "trailing-space"],
)
async def test_a_wrong_or_missing_token_gives_401_and_vault_access_denied(door, stored_key, headers):
    response = await door.post(SSH_KEY, headers=headers)

    assert (response.status_code, response.json()) == (401, {"detail": "invalid_token"})
    assert response.headers["cache-control"] == "no-store"
    [denied] = await denied_rows()
    assert (denied.result, denied.ip) == ("failure", "127.0.0.1")
    assert "caller" not in (denied.result_detail or {})
    assert await opening_rows() == []


async def test_the_health_route_needs_no_token(door):
    response = await door.get("/internal/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert response.headers["cache-control"] == "no-store"


async def test_health_without_the_database_gives_503(caplog):
    @asynccontextmanager
    async def unreachable():
        raise OperationalError("SELECT 1", {}, OSError("the database is down"))
        yield

    app = create_vault_app(vault_settings(), sessions=unreachable, private_half=generate_master_key())
    with caplog.at_level(logging.ERROR, logger="app.executor.vault"):
        async with vault_client(app) as client:
            response = await client.get("/internal/health")

    assert (response.status_code, response.json()) == (503, {"detail": "database_unavailable"})
    assert "the database could not be reached" in caplog.text


def test_missing_tokens_stop_the_start(executor_sessions):
    settings = vault_settings().model_copy(update={"vault_token_collector": None})
    with pytest.raises(RuntimeError, match="^VAULT_TOKEN_COLLECTOR must be set"):
        create_vault_app(settings, sessions=executor_sessions, private_half=generate_master_key())


async def test_the_vault_door_serves_no_documentation(door):
    for path in ("/docs", "/redoc", "/openapi.json"):
        response = await door.get(path)
        assert response.status_code == 404, path


async def test_no_platform_key_gives_404_not_found(door, no_platform_key):
    response = await door.post(SSH_KEY, headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await opening_rows() == []


async def _rows_seen_from_another_connection() -> int:
    """vault_openings rows as a new owner connection sees them: only what is committed."""
    engine = create_async_engine(os.environ["DATABASE_OWNER_URL"], poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return (await connection.execute(text("SELECT count(*) FROM vault_openings"))).scalar_one()
    finally:
        await engine.dispose()


async def test_the_opening_is_committed_before_the_key_is_opened(door, stored_key, monkeypatch):
    seen: list[int] = []
    open_blob = openings.crypto.open_blob

    def spy(*args, **kwargs):
        # open_blob is synchronous: the check runs on its own event loop, in a thread.
        with ThreadPoolExecutor(1) as pool:
            seen.append(pool.submit(asyncio.run, _rows_seen_from_another_connection()).result())
        return open_blob(*args, **kwargs)

    monkeypatch.setattr(openings.crypto, "open_blob", spy)

    response = await door.post(SSH_KEY, headers=bearer())

    assert response.status_code == 200, response.text
    assert seen == [1]


async def test_a_failed_record_opens_nothing(door, stored_key, monkeypatch):
    opened = []

    async def fail(*args, **kwargs):
        raise OperationalError("INSERT", {}, OSError("the database is down"))

    monkeypatch.setattr(openings, "record_opening", fail)
    monkeypatch.setattr(openings.crypto, "open_blob", lambda *args: opened.append(args))

    response = await door.post(SSH_KEY, headers=bearer())

    assert (response.status_code, response.json()) == (503, {"detail": "database_unavailable"})
    assert opened == []
    assert await opening_rows() == []


async def test_an_old_blob_gives_409_not_resealed(door, stored_key):
    async with owner_session() as session:
        await session.execute(text("UPDATE platform_ssh_keys SET sealed = :old"), {"old": os.urandom(12 + 40)})
        await session.commit()

    response = await door.post(SSH_KEY, headers=bearer())

    assert (response.status_code, response.json()) == (409, {"detail": "not_resealed"})
    assert await opening_rows() == []


async def test_a_moved_blob_gives_409_undecryptable(door, stored_key):
    async with owner_session() as session:
        await session.execute(text("UPDATE platform_ssh_keys SET id = gen_random_uuid()"))
        await session.commit()

    response = await door.post(SSH_KEY, headers=bearer())

    assert (response.status_code, response.json()) == (409, {"detail": "undecryptable"})


async def test_no_log_record_holds_the_key(door, stored_key, caplog):
    private, _ = stored_key

    with caplog.at_level(logging.DEBUG):
        response = await door.post(SSH_KEY, headers=bearer(COLLECTOR_TOKEN))
        await door.post(SSH_KEY, headers=bearer("wrong"))

    assert response.status_code == 200
    assert "vault door: collector ssh-key opened" in caplog.text
    logged = caplog.text + "".join(str(record.args) for record in caplog.records)
    assert_no_form(private, logged, "the private key is in a log record")
    for token in TOKENS.values():
        assert token not in logged


def _request() -> Request:
    return Request({"type": "http", "headers": [], "client": ("127.0.0.1", 50000)})


async def test_a_caller_not_allowed_a_kind_gives_403_and_vault_access_denied(executor, executor_sessions):
    door = Openings(executor_sessions, keys.load_key_file())

    await door.require(_request(), "backend", "desktop-password")
    with pytest.raises(OpeningFailed) as refused:
        await door.require(_request(), "collector", "desktop-password")

    assert (refused.value.status, refused.value.detail) == (403, "not_allowed")
    [denied] = await denied_rows()
    assert (denied.result, denied.ip) == ("failure", "127.0.0.1")
    assert denied.result_detail == {"caller": "collector", "kind": "desktop-password"}


def test_the_allow_list():
    assert openings.KINDS == {
        "ssh-key",
        "desktop-password",
        "channel-secret",
        "email-password",
        "recording-key",
        "model-key",
        "embedding-key",
        "agent-key",
    }
    assert openings.ALLOWED == {
        "backend": openings.KINDS
        | {
            "totp-check",
            "command-account-check",
            "redaction",
            "group-redaction",
            "vault-redaction",
            "audit-export-signature",
        },
        "collector": {"ssh-key"},
        "logs": {"ssh-key"},
        "gateway": {"model-key", "embedding-key", "group-redaction"},
        "agent": {"agent-key"},
        "relay": {"agent-key"},
        "indexer": {"vault-redaction"},
    }


# The other openings: the route, the body's field and the answer's field. email-password, model-key and embedding-key
# have no body.
OPENINGS = {
    "desktop-password": ("/internal/openings/desktop-password", "account_id", "password"),
    "channel-secret": ("/internal/openings/channel-secret", "channel_id", "secret"),
    "email-password": ("/internal/openings/email-password", None, "password"),
    "recording-key": ("/internal/openings/recording-key", "session_id", "key"),
    "model-key": ("/internal/openings/model-key", None, "key"),
    "embedding-key": ("/internal/openings/embedding-key", None, "key"),
    "agent-key": ("/internal/openings/agent-key", "agent_profile_id", "key"),
}
TOTP_CHECK = "/internal/openings/totp-check"


async def _sealed(purpose: str, bound_to, value: bytes) -> bytes:
    async with owner_session() as session:
        return await sealing.seal_value(session, purpose, bound_to, value)


@pytest.fixture
async def vault_rows(
    executor, clean_alerts, clean_decision_model, clean_embedding_model
) -> dict[str, tuple[uuid.UUID | None, bytes]]:
    """One row of each kind with a fresh value sealed to it, as the owner: the kind's target ID and the value."""
    group = await make_group("vault door")
    server = await make_server(group.id, "desk-1")
    user, _ = await make_user(enrolled=False)
    desktop = b"desk-canary-" + os.urandom(8).hex().encode()
    channel_secret = json.dumps({"url": "https://hooks.example.com/" + os.urandom(8).hex()}).encode()
    email = b"smtp-canary-" + os.urandom(8).hex().encode()
    recording_key = os.urandom(32)
    model_key = b"model-canary-" + os.urandom(8).hex().encode()
    embedding_key = b"embedding-canary-" + os.urandom(8).hex().encode()
    agent_key = b"agent-canary-" + os.urandom(8).hex().encode()

    account_id, session_id, profile_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    channel = await make_channel("webhook_json", {"url": "https://placeholder.example.com"})
    async with owner_session() as session:
        session.add(
            DesktopAccount(
                id=account_id,
                server_id=server.id,
                username="desk",
                password=await sealing.seal_value(session, "desktop-password", account_id, desktop),
            )
        )
        session.add(
            RemoteSession(
                id=session_id,
                user_id=user.id,
                server_id=server.id,
                server_name=server.name,
                server_group_id=group.id,
                account="ops",
                recording_key=await sealing.seal_value(session, "recording-key", session_id, recording_key),
            )
        )
        await session.execute(
            text("UPDATE notification_channels SET secret = :blob WHERE id = :id"),
            {"blob": await sealing.seal_value(session, "channel-secret", channel.id, channel_secret), "id": channel.id},
        )
        await session.execute(
            text("UPDATE notification_email SET password = :blob"),
            {"blob": await sealing.seal_value(session, "email-password", sealing.EMAIL_ROW, email)},
        )
        await session.execute(
            text("UPDATE decision_model SET api_key = :blob"),
            {"blob": await sealing.seal_value(session, "model-key", sealing.DECISION_MODEL_ROW, model_key)},
        )
        await session.execute(
            text("UPDATE embedding_model SET api_key = :blob"),
            {"blob": await sealing.seal_value(session, "embedding-key", sealing.EMBEDDING_MODEL_ROW, embedding_key)},
        )
        session.add(
            AgentProfile(
                id=profile_id,
                name="vault door",
                backend="litellm",
                model="openrouter/anthropic/claude-sonnet-4.5",
                api_key=await sealing.seal_value(session, "agent-key", profile_id, agent_key),
                key_changed_at=func.now(),
            )
        )
        await session.commit()
    return {
        "desktop-password": (account_id, desktop),
        "channel-secret": (channel.id, channel_secret),
        "email-password": (None, email),
        "recording-key": (session_id, recording_key),
        "model-key": (None, model_key),
        "embedding-key": (None, embedding_key),
        "agent-key": (profile_id, agent_key),
    }


def _body(kind: str, target_id: uuid.UUID | None) -> dict[str, str] | None:
    field = OPENINGS[kind][1]
    return None if field is None else {field: str(target_id)}


@pytest.mark.parametrize("kind", list(OPENINGS))
async def test_the_backend_opens_each_kind(door, vault_rows, kind):
    path, _, answer_field = OPENINGS[kind]
    target_id, value = vault_rows[kind]

    response = await door.post(path, json=_body(kind, target_id), headers=bearer())

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    answered = response.json()
    assert list(answered) == [answer_field]
    opened = base64.b64decode(answered["key"]) if kind == "recording-key" else answered[answer_field].encode()
    assert opened == value
    assert [tuple(row) for row in await opening_rows()] == [(kind, target_id, "backend")]


async def _assert_refused(door, vault_rows, clock, caller: str, token: str, kind: str) -> None:
    if kind == "ssh-key":
        path, body, value = SSH_KEY, None, None
    elif kind == "totp-check":
        user, _ = await make_user(email="totp@example.com", enrolled=False)
        secret = pyotp.random_base32()
        await _set_totp(user.id, "totp_secret", secret)
        path, body, value = TOTP_CHECK, _totp_body(user.id, pyotp.TOTP(secret).at(clock.now)), secret.encode()
    elif kind == "command-account-check":
        path, body, value = COMMAND_ACCOUNT_CHECK, {"server_id": str(uuid.uuid4())}, None
    else:
        target_id, value = vault_rows[kind]
        path, body = OPENINGS[kind][0], _body(kind, target_id)

    response = await door.post(path, json=body, headers=bearer(token))

    assert (response.status_code, response.json()) == (403, {"detail": "not_allowed"})
    if kind == "recording-key":
        # Random bytes are not text: look for the base64 the door would answer, in all its forms, and the hex.
        assert value.hex() not in response.text.lower()
        value = base64.b64encode(value)
    if value is not None:
        assert_no_form(value, response.text, "the refused answer holds the value")
    [denied] = await denied_rows()
    assert denied.result_detail == {"caller": caller, "kind": kind}
    assert await opening_rows() == []


@pytest.mark.parametrize("kind", [*OPENINGS, "totp-check"])
@pytest.mark.parametrize("caller", ["collector", "logs"])
async def test_the_collector_and_logs_worker_are_refused_every_other_kind(door, vault_rows, clock, caller, kind):
    await _assert_refused(door, vault_rows, clock, caller, TOKENS[caller], kind)


@pytest.mark.parametrize("kind", ["model-key", "embedding-key"])
async def test_the_gateway_opens_its_models_keys(door, vault_rows, kind):
    path, _, answer_field = OPENINGS[kind]

    response = await door.post(path, headers=bearer(GATEWAY_TOKEN))

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {answer_field: vault_rows[kind][1].decode()}
    assert [tuple(row) for row in await opening_rows()] == [(kind, None, "gateway")]


@pytest.mark.parametrize(
    "kind",
    ["ssh-key", "email-password", "channel-secret", "desktop-password", "recording-key", "agent-key", "totp-check"],
)
async def test_the_gateway_is_refused_every_other_kind(door, vault_rows, clock, kind):
    await _assert_refused(door, vault_rows, clock, "gateway", GATEWAY_TOKEN, kind)


async def test_the_agent_opens_its_profiles_key(door, vault_rows):
    path, _, answer_field = OPENINGS["agent-key"]
    profile_id, value = vault_rows["agent-key"]

    response = await door.post(path, json=_body("agent-key", profile_id), headers=bearer(AGENT_TOKEN))

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {answer_field: value.decode()}
    assert [tuple(row) for row in await opening_rows()] == [("agent-key", profile_id, "agent")]


@pytest.mark.parametrize(
    "kind",
    [
        "ssh-key",
        "model-key",
        "embedding-key",
        "email-password",
        "channel-secret",
        "desktop-password",
        "recording-key",
        "totp-check",
        "command-account-check",
    ],
)
async def test_the_agent_is_refused_every_other_kind(door, vault_rows, clock, kind):
    await _assert_refused(door, vault_rows, clock, "agent", AGENT_TOKEN, kind)


async def test_the_relay_opens_an_agent_key_and_its_opening_names_relay(door, vault_rows):
    path, _, answer_field = OPENINGS["agent-key"]
    profile_id, value = vault_rows["agent-key"]

    response = await door.post(path, json=_body("agent-key", profile_id), headers=bearer(RELAY_TOKEN))

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {answer_field: value.decode()}
    assert [tuple(row) for row in await opening_rows()] == [("agent-key", profile_id, "relay")]


# Every route of the vault door but agent-key and health (test_audit_coverage pins them), with a body that would pass
# its checks, and the kind the refusal names.
_ANY_ID = str(uuid.uuid4())
RELAY_REFUSED = [
    ("/internal/openings/ssh-key", None, "ssh-key"),
    ("/internal/openings/desktop-password", {"account_id": _ANY_ID}, "desktop-password"),
    ("/internal/openings/channel-secret", {"channel_id": _ANY_ID}, "channel-secret"),
    ("/internal/openings/email-password", None, "email-password"),
    ("/internal/openings/recording-key", {"session_id": _ANY_ID}, "recording-key"),
    (
        "/internal/openings/totp-check",
        {"user_id": _ANY_ID, "code": "123456", "pending": False, "last_step": None},
        "totp-check",
    ),
    ("/internal/openings/model-key", None, "model-key"),
    ("/internal/openings/embedding-key", None, "embedding-key"),
    ("/internal/command-account-check", {"server_id": _ANY_ID}, "command-account-check"),
    ("/internal/redactions", {"server_id": _ANY_ID, "texts": ["text"]}, "redaction"),
    ("/internal/signatures/audit-export", {"manifest": base64.b64encode(b"{}").decode()}, "audit-export-signature"),
]


@pytest.mark.parametrize(("path", "body", "kind"), RELAY_REFUSED, ids=[kind for _, _, kind in RELAY_REFUSED])
async def test_the_relay_may_ask_nothing_but_agent_key(door, executor, path, body, kind):
    response = await door.post(path, json=body, headers=bearer(RELAY_TOKEN))

    assert (response.status_code, response.json()) == (403, {"detail": "not_allowed"})
    [denied] = await denied_rows()
    assert (denied.result, denied.ip) == ("failure", "127.0.0.1")
    assert denied.result_detail == {"caller": "relay", "kind": kind}
    assert await opening_rows() == []


async def _set_totp(user_id: uuid.UUID, column: str, secret: str) -> None:
    blob = await _sealed("totp-secret", user_id, secret.encode())
    async with owner_session() as session:
        await session.execute(text(f"UPDATE users SET {column} = :blob WHERE id = :id"), {"blob": blob, "id": user_id})
        await session.commit()


def _totp_body(user_id: uuid.UUID, code: str, *, pending: bool = False, last_step: int | None = None) -> dict:
    return {"user_id": str(user_id), "code": code, "pending": pending, "last_step": last_step}


@pytest.fixture
async def totp_user(executor, clean_auth):
    user, _ = await make_user(enrolled=False)
    return user


async def test_totp_check_answers_the_step_and_writes_no_row(door, totp_user, clock):
    secret = pyotp.random_base32()
    await _set_totp(totp_user.id, "totp_secret", secret)

    body = _totp_body(totp_user.id, pyotp.TOTP(secret).at(clock.now))

    response = await door.post(TOTP_CHECK, json=body, headers=bearer())

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"step": int(clock.now.timestamp()) // 30}
    assert await opening_rows() == []


async def test_totp_check_refuses_a_used_step(door, totp_user, clock):
    secret = pyotp.random_base32()
    await _set_totp(totp_user.id, "totp_secret", secret)
    step = int(clock.now.timestamp()) // 30
    body = _totp_body(totp_user.id, pyotp.TOTP(secret).at(clock.now), last_step=step)

    response = await door.post(TOTP_CHECK, json=body, headers=bearer())

    assert (response.status_code, response.json()) == (200, {"step": None})


async def test_totp_check_pending_reads_the_pending_secret(door, totp_user, clock):
    active, pending = pyotp.random_base32(), pyotp.random_base32()
    await _set_totp(totp_user.id, "totp_secret", active)
    await _set_totp(totp_user.id, "totp_pending_secret", pending)
    step = int(clock.now.timestamp()) // 30

    async def check(secret: str, is_pending: bool):
        body = _totp_body(totp_user.id, pyotp.TOTP(secret).at(clock.now), pending=is_pending)
        return (await door.post(TOTP_CHECK, json=body, headers=bearer())).json()

    assert await check(pending, True) == {"step": step}
    assert await check(active, True) == {"step": None}
    assert await check(active, False) == {"step": step}


@pytest.mark.parametrize("pending", [False, True])
async def test_totp_check_with_no_secret_gives_404(door, totp_user, pending):
    response = await door.post(TOTP_CHECK, json=_totp_body(totp_user.id, "123456", pending=pending), headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_totp_check_for_a_missing_user_gives_404(door, totp_user):
    response = await door.post(TOTP_CHECK, json=_totp_body(uuid.uuid4(), "123456"), headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


COMMAND_ACCOUNT_CHECK = "/internal/command-account-check"


async def _command_account_server(fake_server, name: str, account: str | None):
    """A server pinned to the fake server whose commands run as `account` (None: as megoo)."""
    from executor_helpers import server

    target = await server(fake_server, name)
    settings = {"username": "megoo", "command_account": account}
    async with owner_session() as session:
        await session.execute(
            text("UPDATE servers SET connection_settings = CAST(:s AS jsonb) WHERE id = :id"),
            {"s": json.dumps(settings), "id": target.id},
        )
        await session.commit()
    return target


@pytest.mark.parametrize(
    ("account", "answer"),
    [
        (None, {"status": "not_run", "reason": None}),
        ("megoo-run", {"status": "passed", "reason": None}),
        ("ops", {"status": "failed", "reason": "key_refused"}),
    ],
)
async def test_the_command_account_check_signs_in_with_the_commands_key(door, fake_server, account, answer):
    target = await _command_account_server(fake_server, f"cmd-{uuid.uuid4().hex[:8]}", account)

    response = await door.post(COMMAND_ACCOUNT_CHECK, json={"server_id": str(target.id)}, headers=bearer())

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == answer
    assert await opening_rows() == []


async def test_the_command_account_check_fails_no_sudo_for_an_account_without_it(door, fake_server):
    # megoo-run without its sudo rule for the while: it signs in, but sudo -n true fails.
    rule = "/etc/sudoers.d/megoo-run-megoo-run"
    moved = fake_server.exec("mv", rule, "/root/megoo-run-rule")
    assert moved.returncode == 0, moved.stderr
    try:
        target = await _command_account_server(fake_server, "cmd-nosudo", "megoo-run")
        response = await door.post(COMMAND_ACCOUNT_CHECK, json={"server_id": str(target.id)}, headers=bearer())
    finally:
        fake_server.exec("mv", "/root/megoo-run-rule", rule)

    assert (response.status_code, response.json()) == (200, {"status": "failed", "reason": "no_sudo"})


async def test_the_command_account_check_of_a_missing_server_gives_404(door, executor):
    response = await door.post(COMMAND_ACCOUNT_CHECK, json={"server_id": str(uuid.uuid4())}, headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


@pytest.mark.parametrize("caller", ["collector", "logs", "gateway"])
async def test_only_the_backend_may_ask_the_command_account_check(door, fake_server, caller):
    target = await _command_account_server(fake_server, f"cmd-{caller}", "megoo-run")
    token = {**TOKENS, "gateway": GATEWAY_TOKEN}[caller]
    sign_ins = fake_server.sign_ins()

    response = await door.post(COMMAND_ACCOUNT_CHECK, json={"server_id": str(target.id)}, headers=bearer(token))

    assert (response.status_code, response.json()) == (403, {"detail": "not_allowed"})
    [denied] = await denied_rows()
    assert denied.result_detail == {"caller": caller, "kind": "command-account-check"}
    assert fake_server.sign_ins() == sign_ins


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (OPENINGS["desktop-password"][0], {"account_id": str(uuid.uuid4()), "extra": 1}),
        (OPENINGS["desktop-password"][0], {"account_id": "not-a-uuid"}),
        (OPENINGS["channel-secret"][0], {}),
        (OPENINGS["recording-key"][0], {"session_id": "not-a-uuid"}),
        (TOTP_CHECK, {**_totp_body(uuid.uuid4(), "123456"), "extra": 1}),
        (TOTP_CHECK, _totp_body(uuid.uuid4(), "")),
        (TOTP_CHECK, _totp_body(uuid.uuid4(), "1" * 17)),
        (COMMAND_ACCOUNT_CHECK, {"server_id": "not-a-uuid"}),
        (COMMAND_ACCOUNT_CHECK, {"server_id": str(uuid.uuid4()), "extra": 1}),
        (OPENINGS["agent-key"][0], {"agent_profile_id": "not-a-uuid"}),
        (OPENINGS["agent-key"][0], {"agent_profile_id": str(uuid.uuid4()), "extra": 1}),
    ],
    ids=[
        "extra-field",
        "bad-uuid",
        "missing-field",
        "bad-session-uuid",
        "totp-extra",
        "empty-code",
        "long-code",
        "account-check-bad-uuid",
        "account-check-extra",
        "agent-key-bad-uuid",
        "agent-key-extra",
    ],
)
async def test_a_body_that_does_not_fit_gives_422(door, executor, path, body):
    response = await door.post(path, json=body, headers=bearer())

    assert response.status_code == 422, response.text
    assert await opening_rows() == []


@pytest.mark.parametrize(
    ("kind", "clear"),
    [
        ("desktop-password", None),
        ("channel-secret", None),
        ("recording-key", None),
        ("email-password", "UPDATE notification_email SET password = NULL"),
        ("recording-key", "UPDATE remote_sessions SET recording_key = NULL"),
        ("model-key", "UPDATE decision_model SET api_key = NULL"),
        ("embedding-key", "UPDATE embedding_model SET api_key = NULL"),
        ("agent-key", None),
        ("agent-key", "UPDATE agent_profiles SET api_key = NULL, key_changed_at = NULL"),
    ],
    ids=[
        "no-account",
        "no-channel",
        "no-session",
        "null-email-password",
        "null-recording-key",
        "null-model-key",
        "null-embedding-key",
        "no-profile",
        "null-agent-key",
    ],
)
async def test_not_found_for_a_missing_row_or_null_value(door, vault_rows, kind, clear):
    target_id = vault_rows[kind][0]
    if clear is None:
        target_id = uuid.uuid4()
    else:
        async with owner_session() as session:
            await session.execute(text(clear))
            await session.commit()

    response = await door.post(OPENINGS[kind][0], json=_body(kind, target_id), headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await opening_rows() == []


REDACTIONS = "/internal/redactions"
DB_PASS = b"hunter2/hunter2"
API_TOKEN = b"tok-0123456789abcdefg"
OTHER_KEY = b"other-server-value"


@pytest.fixture
async def redaction_server(executor) -> uuid.UUID:
    """A server allowed DB_PASS and API_TOKEN, and a server of the same group allowed OTHER_KEY."""
    group = await make_group("redactions")
    server = await make_server(group.id, "redact-1")
    other = await make_server(group.id, "redact-2")
    await stored_secret("DB_PASS", DB_PASS, server_id=server.id, group_id=group.id)
    await stored_secret("API_TOKEN", API_TOKEN, server_id=server.id, group_id=group.id)
    await stored_secret("OTHER_KEY", OTHER_KEY, server_id=other.id, group_id=group.id)
    return server.id


def _redaction(server_id, texts: list[str]) -> dict:
    return {"server_id": str(server_id), "texts": texts}


async def test_the_backend_redacts_each_form_of_the_servers_secrets(door, redaction_server, caplog):
    texts = [
        f"pw={DB_PASS.decode()} token={API_TOKEN.decode()}",
        f"hex {DB_PASS.hex()}",
        f"b64 {base64.b64encode(API_TOKEN).decode()}",
        f"url ?p={quote(DB_PASS.decode(), safe='')}",
        f"other {OTHER_KEY.decode()}",
    ]

    with caplog.at_level(logging.DEBUG):
        response = await door.post(REDACTIONS, json=_redaction(redaction_server, texts), headers=bearer())

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "texts": [
            "pw=[REDACTED:DB_PASS] token=[REDACTED:API_TOKEN]",
            "hex [REDACTED:DB_PASS]",
            "b64 [REDACTED:API_TOKEN]",
            "url ?p=[REDACTED:DB_PASS]",
            f"other {OTHER_KEY.decode()}",
        ],
        "markers": [2, 1, 1, 1, 0],
    }
    assert [tuple(row) for row in await opening_rows()] == [("redaction", redaction_server, "backend")]
    assert "vault door: backend redaction redacted" in caplog.text
    logged = caplog.text + "".join(str(record.args) for record in caplog.records)
    for value in (DB_PASS, API_TOKEN, OTHER_KEY):
        assert_no_form(value, logged, "a value is in a log record")


@pytest.mark.parametrize("caller", ["collector", "logs", "gateway", "agent", "indexer"])
async def test_only_the_backend_may_ask_a_redaction(door, redaction_server, caller):
    token = {**TOKENS, "gateway": GATEWAY_TOKEN, "agent": AGENT_TOKEN, "indexer": INDEXER_TOKEN}[caller]

    response = await door.post(REDACTIONS, json=_redaction(redaction_server, [DB_PASS.decode()]), headers=bearer(token))

    assert (response.status_code, response.json()) == (403, {"detail": "not_allowed"})
    assert_no_form(DB_PASS, response.text, "the refused answer holds the value")
    [denied] = await denied_rows()
    assert denied.result_detail == {"caller": caller, "kind": "redaction"}
    assert await opening_rows() == []


async def test_a_redaction_for_an_unknown_server_gives_404(door, redaction_server):
    response = await door.post(REDACTIONS, json=_redaction(uuid.uuid4(), ["text"]), headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await opening_rows() == []


async def test_a_redaction_for_a_server_without_allowed_secrets_answers_the_texts_unchanged(door, redaction_server):
    group = await make_group("no secrets")
    bare = await make_server(group.id, "redact-bare")
    texts = [f"pw={DB_PASS.decode()}", "nothing here"]

    response = await door.post(REDACTIONS, json=_redaction(bare.id, texts), headers=bearer())

    assert response.status_code == 200, response.text
    assert response.json() == {"texts": texts, "markers": [0, 0]}
    assert await opening_rows() == []


async def test_a_redaction_of_a_secret_that_does_not_open_gives_409_undecryptable(door, redaction_server):
    async with owner_session() as session:
        await session.execute(text("UPDATE secret_values SET ciphertext = decode(repeat('00ff', 16), 'hex')"))
        await session.commit()

    response = await door.post(REDACTIONS, json=_redaction(redaction_server, [DB_PASS.decode()]), headers=bearer())

    assert (response.status_code, response.json()) == (409, {"detail": "undecryptable"})
    assert_no_form(DB_PASS, response.text, "the refused answer holds the value")


@pytest.mark.parametrize(
    "texts",
    [[], ["x"] * 6, ["x" * 65_537]],
    ids=["no-text", "six-texts", "long-text"],
)
async def test_a_redaction_that_does_not_fit_gives_422(door, redaction_server, texts):
    response = await door.post(REDACTIONS, json=_redaction(redaction_server, texts), headers=bearer())

    assert response.status_code == 422, response.text
    assert await opening_rows() == []


GROUP_KEY = b"group-wide-value"
PLATFORM_KEY = b"platform-wide-value"
ELSEWHERE_KEY = b"elsewhere-only-value"


@pytest.fixture
async def redaction_group(executor) -> uuid.UUID:
    """A group with its own secret GROUP_KEY, allowed on no server, and a server allowed the platform secret
    PLATFORM_KEY; another group's secret ELSEWHERE_KEY is allowed only on that group's server."""
    group = await make_group("group redactions")
    server = await make_server(group.id, "group-redact-1")
    elsewhere = await make_group("elsewhere")
    elsewhere_server = await make_server(elsewhere.id, "elsewhere-1")
    await stored_secret("GROUP_KEY", GROUP_KEY, group_id=group.id)
    await stored_secret("PLATFORM_KEY", PLATFORM_KEY, server_id=server.id)
    await stored_secret("ELSEWHERE_KEY", ELSEWHERE_KEY, server_id=elsewhere_server.id, group_id=elsewhere.id)
    return group.id


SCOPE_TEXTS = [f"g={GROUP_KEY.decode()}", f"p={PLATFORM_KEY.decode()}", f"e={ELSEWHERE_KEY.decode()}"]


async def test_a_group_redaction_uses_the_groups_secrets_and_those_allowed_on_its_servers(
    door, redaction_group, caplog
):
    body = {"server_group_id": str(redaction_group), "texts": SCOPE_TEXTS}

    with caplog.at_level(logging.DEBUG):
        response = await door.post(REDACTIONS, json=body, headers=bearer())

    assert response.status_code == 200, response.text
    assert response.json() == {
        "texts": ["g=[REDACTED:GROUP_KEY]", "p=[REDACTED:PLATFORM_KEY]", f"e={ELSEWHERE_KEY.decode()}"],
        "markers": [1, 1, 0],
    }
    assert [tuple(row) for row in await opening_rows()] == [("group-redaction", redaction_group, "backend")]
    assert "vault door: backend group-redaction redacted" in caplog.text
    logged = caplog.text + "".join(str(record.args) for record in caplog.records)
    for value in (GROUP_KEY, PLATFORM_KEY, ELSEWHERE_KEY):
        assert_no_form(value, logged, "a value is in a log record")


async def test_the_gateway_redacts_for_a_group(door, redaction_group):
    body = {"server_group_id": str(redaction_group), "texts": SCOPE_TEXTS}
    as_the_backend = await door.post(REDACTIONS, json=body, headers=bearer())
    async with owner_session() as session:
        await session.execute(text("DELETE FROM vault_openings"))
        await session.commit()

    response = await door.post(REDACTIONS, json=body, headers=bearer(GATEWAY_TOKEN))

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == as_the_backend.json()
    assert response.json()["markers"] == [1, 1, 0]
    assert [tuple(row) for row in await opening_rows()] == [("group-redaction", redaction_group, "gateway")]


async def test_a_vault_redaction_uses_every_secret(door, redaction_group, caplog):
    with caplog.at_level(logging.DEBUG):
        response = await door.post(REDACTIONS, json={"vault": True, "texts": SCOPE_TEXTS}, headers=bearer())

    assert response.status_code == 200, response.text
    assert response.json() == {
        "texts": ["g=[REDACTED:GROUP_KEY]", "p=[REDACTED:PLATFORM_KEY]", "e=[REDACTED:ELSEWHERE_KEY]"],
        "markers": [1, 1, 1],
    }
    assert [tuple(row) for row in await opening_rows()] == [("vault-redaction", None, "backend")]
    assert "vault door: backend vault-redaction redacted" in caplog.text


async def test_the_indexer_redacts_with_every_secret_of_the_vault(door, redaction_group):
    response = await door.post(
        REDACTIONS, json={"vault": True, "texts": SCOPE_TEXTS}, headers=bearer(INDEXER_TOKEN)
    )

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "texts": ["g=[REDACTED:GROUP_KEY]", "p=[REDACTED:PLATFORM_KEY]", "e=[REDACTED:ELSEWHERE_KEY]"],
        "markers": [1, 1, 1],
    }
    assert [tuple(row) for row in await opening_rows()] == [("vault-redaction", None, "indexer")]


async def test_a_group_redaction_for_an_unknown_group_gives_404(door, redaction_group):
    body = {"server_group_id": str(uuid.uuid4()), "texts": ["text"]}

    response = await door.post(REDACTIONS, json=body, headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await opening_rows() == []


async def test_a_group_or_vault_redaction_without_secrets_records_nothing(door, executor):
    group = await make_group("no secrets")
    await make_server(group.id, "bare-1")
    async with owner_session() as session:
        await session.execute(text("DELETE FROM secrets"))
        await session.commit()
    texts = [f"pw={DB_PASS.decode()}", "nothing here"]

    for scope in ({"server_group_id": str(group.id)}, {"vault": True}):
        response = await door.post(REDACTIONS, json={**scope, "texts": texts}, headers=bearer())

        assert response.status_code == 200, response.text
        assert response.json() == {"texts": texts, "markers": [0, 0]}
    assert await opening_rows() == []


@pytest.mark.parametrize(
    ("caller", "kind"),
    [
        *((caller, "group-redaction") for caller in ("collector", "logs", "agent", "relay", "indexer")),
        *((caller, "vault-redaction") for caller in ("collector", "logs", "gateway", "agent", "relay")),
    ],
)
async def test_every_other_caller_is_refused_a_group_or_vault_redaction(door, redaction_group, caller, kind):
    others = {"gateway": GATEWAY_TOKEN, "agent": AGENT_TOKEN, "relay": RELAY_TOKEN, "indexer": INDEXER_TOKEN}
    token = {**TOKENS, **others}[caller]
    scope = {"server_group_id": str(redaction_group)} if kind == "group-redaction" else {"vault": True}

    response = await door.post(
        REDACTIONS, json={**scope, "texts": [GROUP_KEY.decode()]}, headers=bearer(token)
    )

    assert (response.status_code, response.json()) == (403, {"detail": "not_allowed"})
    assert_no_form(GROUP_KEY, response.text, "the refused answer holds the value")
    [denied] = await denied_rows()
    assert denied.result_detail == {"caller": caller, "kind": kind}
    assert await opening_rows() == []


@pytest.mark.parametrize(
    "scope",
    [{}, {"server_id": "server", "vault": True}, {"server_group_id": "group", "server_id": "server"}],
    ids=["no-scope", "server-and-vault", "group-and-server"],
)
async def test_a_redaction_with_two_scopes_or_none_gives_422(door, redaction_server, scope):
    ids = {"server": str(redaction_server), "group": str(uuid.uuid4())}
    body = {key: ids.get(value, value) if isinstance(value, str) else value for key, value in scope.items()}

    response = await door.post(REDACTIONS, json={**body, "texts": ["text"]}, headers=bearer())

    assert response.status_code == 422, response.text
    assert await opening_rows() == []


SIGNATURE = "/internal/signatures/audit-export"


@pytest.fixture
async def no_export_key(executor):
    async with owner_session() as session:
        await session.execute(text("DELETE FROM audit_export_keys"))
        await session.commit()


@pytest.fixture
async def export_key_row(executor_sessions, no_export_key) -> AuditExportKey:
    """The signing key made as at the executor's first start: its whole row."""
    await export_key.ensure(executor_sessions)
    async with executor_sessions() as session:
        return await export_key.active(session)


def _manifest(key_id: uuid.UUID) -> bytes:
    """A manifest of this format naming the key key_id, as the bytes the backend asks to be signed."""
    m = manifest.Manifest(
        format=manifest.FORMAT,
        export_id=uuid.uuid4(),
        exported_at="2026-12-15T10:00:00.000Z",
        exported_by=manifest.ExportedBy(id=str(uuid.uuid4()), name="Auditor"),
        reason=None,
        filters={},
        events=manifest.EventsPart(file="events.jsonl", format="jsonl", count=0, sha256="0" * 64),
        chain=manifest.ChainPart(
            head=manifest.HeadRef(seq=0, hash="0" * 64), first=None, last=None, hashes_sha256="0" * 64
        ),
        key=manifest.KeyPart(id=key_id, algorithm="ed25519", fingerprint="SHA256:" + "0" * 64),
    )
    return manifest.manifest_bytes(m)


def _asked(data: bytes) -> dict[str, str]:
    return {"manifest": base64.b64encode(data).decode()}


async def test_the_backend_gets_a_manifest_signed_and_the_opening_recorded(door, export_key_row):
    data = _manifest(export_key_row.id)

    response = await door.post(SIGNATURE, json=_asked(data), headers=bearer())

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    answered = response.json()
    assert list(answered) == ["key_id", "signature"]
    assert answered["key_id"] == str(export_key_row.id)
    signature = base64.b64decode(answered["signature"], validate=True)
    assert len(signature) == 64
    Ed25519PublicKey.from_public_bytes(export_key_row.public_key).verify(signature, data)
    assert [tuple(row) for row in await opening_rows()] == [("audit-export-signature", export_key_row.id, "backend")]


@pytest.mark.parametrize("caller", ["collector", "logs", "gateway", "agent", "indexer"])
async def test_every_other_caller_is_refused_a_signature(door, export_key_row, caller):
    token = {**TOKENS, "gateway": GATEWAY_TOKEN, "agent": AGENT_TOKEN, "indexer": INDEXER_TOKEN}[caller]

    response = await door.post(SIGNATURE, json=_asked(_manifest(export_key_row.id)), headers=bearer(token))

    assert (response.status_code, response.json()) == (403, {"detail": "not_allowed"})
    [denied] = await denied_rows()
    assert denied.result_detail == {"caller": caller, "kind": "audit-export-signature"}
    assert await opening_rows() == []


def _another_format(key_id: uuid.UUID) -> str:
    document = json.loads(_manifest(key_id))
    document["format"] = "megooitadmin.audit-export.v2"
    return base64.b64encode(json.dumps(document).encode()).decode()


def _too_long(key_id: uuid.UUID) -> str:
    data = _manifest(key_id)
    return base64.b64encode(data + b" " * (manifest.MAX_MANIFEST + 1 - len(data))).decode()


@pytest.mark.parametrize(
    "asked",
    [
        lambda _: base64.b64encode(b"hello").decode(),
        lambda key_id: base64.b64encode(json.dumps([json.loads(_manifest(key_id))]).encode()).decode(),
        _another_format,
        _too_long,
        lambda key_id: _asked(_manifest(key_id))["manifest"][:-2] + "!=",
    ],
    ids=["hello", "array", "another-format", "64-kib-and-one", "bad-base64"],
)
async def test_bytes_that_are_not_a_manifest_of_this_format_are_refused(door, export_key_row, asked):
    response = await door.post(SIGNATURE, json={"manifest": asked(export_key_row.id)}, headers=bearer())

    assert (response.status_code, response.json()) == (422, {"detail": "not_a_manifest"})
    assert await opening_rows() == []


async def test_a_manifest_naming_another_key_is_refused(door, export_key_row):
    response = await door.post(SIGNATURE, json=_asked(_manifest(uuid.uuid4())), headers=bearer())

    assert (response.status_code, response.json()) == (409, {"detail": "not_the_active_key"})
    assert await opening_rows() == []


async def test_no_key_gives_404(door, no_export_key):
    response = await door.post(SIGNATURE, json=_asked(_manifest(uuid.uuid4())), headers=bearer())

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await opening_rows() == []


async def test_no_log_record_holds_the_manifest_or_the_signature(door, export_key_row, caplog):
    asked = _asked(_manifest(export_key_row.id))

    with caplog.at_level(logging.DEBUG):
        response = await door.post(SIGNATURE, json=asked, headers=bearer())

    assert response.status_code == 200, response.text
    assert "vault door: backend audit-export-signature signed" in caplog.text
    logged = caplog.text + "".join(str(record.args) for record in caplog.records)
    signature = response.json()["signature"]
    for value in (asked["manifest"], signature, base64.b64decode(signature).hex()):
        assert value not in logged
