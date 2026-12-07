"""The vault door (MITA-44): each caller's token tells the executor who asks, a fixed list says what it may ask, and
an opening is recorded in vault_openings and committed before the blob is opened. Every answer carries
Cache-Control: no-store, and no log record holds a value."""

import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import asyncssh
import pytest
from conftest import owner_session
from security.test_secret_leak import assert_no_form
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request
from vault_door_helpers import (
    BACKEND_TOKEN,
    COLLECTOR_TOKEN,
    LOGS_TOKEN,
    vault_app,
    vault_client,
    vault_settings,
)

from app.executor import openings
from app.executor.openings import OpeningFailed, Openings
from app.executor.vault_door import create_vault_app
from app.vault import keys, platform_key
from app.vault.crypto import generate_master_key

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
    assert openings.KINDS == {"ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key"}
    assert openings.ALLOWED == {
        "backend": openings.KINDS | {"totp-check"},
        "collector": {"ssh-key"},
        "logs": {"ssh-key"},
    }
