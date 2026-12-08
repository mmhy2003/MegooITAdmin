"""The backend's re-seal: every old blob, under a key derived from AUTH_SECRET_KEY, is rewritten once as a sealed blob
in the same column, and still opens to the same value. An old blob that does not open is counted and left, a pass
without AUTH_SECRET_KEY changes nothing, and a pass waits for the master key."""

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass

import pytest
from auth_helpers import events, make_user
from conftest import owner_session
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import text
from vault_door_helpers import forget_master_key, open_column
from vault_helpers import make_group, make_server

from app.core.config import Settings, get_settings
from app.main import create_app
from app.vault import keys, reseal
from app.vault.crypto import ALGORITHM, is_sealed_blob
from app.vault.door import resealed, unmark_resealed

EMAIL_ROW = b"notification_email"


def _hkdf(info: bytes) -> bytes:
    key = bytes.fromhex(get_settings().auth_secret_key)
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(key)


def old_blob(purpose: str, row_id, value: bytes) -> bytes:
    """A value as the platform encrypted it before the vault held it: AES-256-GCM under its kind's HKDF key of
    AUTH_SECRET_KEY (an authenticator secret under AUTH_SECRET_KEY itself), bound to its row."""
    if purpose == "desktop-password":
        key, associated = _hkdf(b"megooitadmin desktop passwords"), b"desktop-account:" + row_id.bytes
    elif purpose == "channel-secret":
        key, associated = _hkdf(b"megooitadmin notification secrets"), row_id.bytes
    elif purpose == "email-password":
        key, associated = _hkdf(b"megooitadmin notification secrets"), EMAIL_ROW
    elif purpose == "recording-key":
        key, associated = _hkdf(b"megooitadmin session recordings"), b"recording-key:" + row_id.bytes
    else:
        key, associated = bytes.fromhex(get_settings().auth_secret_key), row_id.bytes
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, value, associated)


@dataclass(frozen=True)
class Planted:
    purpose: str
    table: str
    column: str
    row_id: object  # a UUID, or 1 for the email row
    value: bytes

    @property
    def bound_to(self) -> str:
        return "notification_email" if self.purpose == "email-password" else str(self.row_id)


async def _execute(sql: str, **values) -> None:
    async with owner_session() as session:
        await session.execute(text(sql), values)
        await session.commit()


async def read_column(planted: Planted) -> bytes | None:
    async with owner_session() as session:
        return await session.scalar(
            text(f"SELECT {planted.column} FROM {planted.table} WHERE id = :id"), {"id": planted.row_id}
        )


async def plant(column: str, value: bytes, *, blob: bytes | None = None) -> Planted:
    """Inserts, as the owner, a row whose column holds an old blob of the value (or the given blob)."""
    if column == "desktop-password":
        server_id = await make_server(await make_group(f"g-{uuid.uuid4().hex[:6]}"), f"s-{uuid.uuid4().hex[:6]}")
        planted = Planted("desktop-password", "server_desktop_accounts", "password", uuid.uuid4(), value)
        await _execute(
            "INSERT INTO server_desktop_accounts (id, server_id, username, password) VALUES (:id, :server, 'ops', :blob)",
            id=planted.row_id, server=server_id, blob=blob or old_blob(planted.purpose, planted.row_id, value),
        )
    elif column == "channel-secret":
        planted = Planted("channel-secret", "notification_channels", "secret", uuid.uuid4(), value)
        await _execute(
            "INSERT INTO notification_channels (id, name, kind, secret, hint)"
            " VALUES (:id, :name, 'webhook_json', :blob, 'test')",
            id=planted.row_id, name=f"c-{planted.row_id.hex[:6]}",
            blob=blob or old_blob(planted.purpose, planted.row_id, value),
        )
    elif column == "email-password":
        planted = Planted("email-password", "notification_email", "password", 1, value)
        await _execute(
            "UPDATE notification_email SET password = :blob WHERE id = 1",
            blob=blob or old_blob(planted.purpose, planted.row_id, value),
        )
    elif column == "recording-key":
        user, _ = await make_user(email=f"{uuid.uuid4().hex[:8]}@example.com", enrolled=False)
        planted = Planted("recording-key", "remote_sessions", "recording_key", uuid.uuid4(), value)
        await _execute(
            "INSERT INTO remote_sessions (id, user_id, server_name, server_group_id, account, recording_key)"
            " VALUES (:id, :user, 'shell-1', gen_random_uuid(), 'ops', :blob)",
            id=planted.row_id, user=user.id, blob=blob or old_blob(planted.purpose, planted.row_id, value),
        )
    else:
        user, _ = await make_user(email=f"{uuid.uuid4().hex[:8]}@example.com", enrolled=False)
        planted = Planted("totp-secret", "users", column, user.id, value)
        await _execute(
            f"UPDATE users SET {column} = :blob WHERE id = :id",
            id=user.id, blob=blob or old_blob(planted.purpose, planted.row_id, value),
        )
    return planted


COLUMNS = ["desktop-password", "channel-secret", "email-password", "recording-key", "totp_secret", "totp_pending_secret"]
VALUES = {
    "desktop-password": b"Correct horse 1!",
    "channel-secret": b'{"url": "https://hooks.example.com/abc"}',
    "email-password": b"smtp-password",
    "recording-key": bytes(range(32)),
    "totp_secret": b"JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
    "totp_pending_secret": b"KRSXG5DSNFXGOIDBKRSXG5DSNFXGOIDB",
}


@pytest.fixture
async def vault(clean_alerts, vault_door):
    """No account, server, channel or email password, no audit event, a registered master key, and the re-seal flag
    put back afterwards."""
    yield
    unmark_resealed()


@pytest.fixture
def clear_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def register_master_key() -> None:
    """Registers this run's master key again as the owner, as the vault_door fixture does."""
    key = keys.load_key_file(keys.key_path())
    await _execute(
        "INSERT INTO vault_keys (id, algorithm, public_key) VALUES (gen_random_uuid(), :alg, :key)",
        alg=ALGORITHM, key=key.public_half(),
    )


@pytest.mark.parametrize("column", COLUMNS)
async def test_each_column_is_resealed_and_opens_to_the_same_value(vault, column):
    planted = await plant(column, VALUES[column])
    counts = await reseal.reseal_pass()
    blob = await read_column(planted)
    assert is_sealed_blob(blob)
    assert open_column(planted.purpose, planted.bound_to, blob) == planted.value
    assert counts.resealed[planted.purpose] == 1
    assert sum(counts.unreadable.values()) == 0


async def test_an_unreadable_old_blob_is_counted_and_left(vault):
    good = await plant("channel-secret", b'{"url": "https://hooks.example.com/good"}')
    garbage = os.urandom(60)
    bad = await plant("channel-secret", b"", blob=garbage)
    counts = await reseal.reseal_pass(batch=1)
    assert await read_column(bad) == garbage
    assert is_sealed_blob(await read_column(good))
    assert counts.resealed["channel-secret"] == 1
    assert counts.unreadable["channel-secret"] == 1


async def test_without_the_key_nothing_changes(vault, monkeypatch, clear_settings, caplog):
    planted = [await plant(column, VALUES[column]) for column in ("desktop-password", "totp_secret")]
    before = [await read_column(p) for p in planted]
    monkeypatch.setenv("AUTH_SECRET_KEY", "")
    get_settings.cache_clear()
    caplog.set_level(logging.WARNING, logger="app.vault.reseal")
    counts = await reseal.run(poll=0.01)
    assert [await read_column(p) for p in planted] == before
    assert sum(counts.resealed.values()) == sum(counts.unreadable.values()) == 0
    assert "2 values wait for AUTH_SECRET_KEY to be re-sealed" in caplog.text
    assert resealed()
    assert await events(reseal.RESEALED) == []


async def test_without_a_master_key_it_waits(vault):
    planted = await plant("recording-key", VALUES["recording-key"])
    await forget_master_key()
    running = asyncio.create_task(reseal.run(poll=0.01))
    await asyncio.sleep(0.1)
    assert not running.done()
    assert not is_sealed_blob(await read_column(planted))
    await register_master_key()
    counts = await asyncio.wait_for(running, timeout=5)
    assert counts.resealed["recording-key"] == 1
    assert open_column("recording-key", planted.bound_to, await read_column(planted)) == planted.value


async def test_a_pass_without_a_master_key_returns_none(vault):
    await forget_master_key()
    assert await reseal.reseal_pass() is None


async def test_a_second_pass_does_nothing_and_writes_no_event(vault):
    planted = await plant("desktop-password", VALUES["desktop-password"])
    await reseal.reseal_pass()
    blob = await read_column(planted)
    assert len(await events(reseal.RESEALED)) == 1
    counts = await reseal.reseal_pass()
    assert sum(counts.resealed.values()) == sum(counts.unreadable.values()) == 0
    assert await read_column(planted) == blob
    assert len(await events(reseal.RESEALED)) == 1


async def test_the_event_counts_per_kind(vault):
    for column in ("desktop-password", "totp_secret", "totp_pending_secret", "email-password"):
        await plant(column, VALUES[column])
    await plant("recording-key", b"", blob=os.urandom(60))
    await reseal.reseal_pass()
    [event] = await events(reseal.RESEALED)
    assert event.actor_type == "system" and event.actor_name == "backend"
    assert event.result == "success"
    assert event.result_detail == {
        "resealed": {
            "desktop-password": 1, "channel-secret": 0, "email-password": 1, "recording-key": 0, "totp-secret": 2,
        },
        "unreadable": {
            "desktop-password": 0, "channel-secret": 0, "email-password": 0, "recording-key": 1, "totp-secret": 0,
        },
    }
    for value in VALUES.values():
        assert value.decode("latin-1") not in str(event.result_detail)


async def test_run_marks_the_door_resealed(vault):
    await plant("channel-secret", VALUES["channel-secret"])
    assert not resealed()
    counts = await reseal.run(poll=0.01)
    assert counts.resealed["channel-secret"] == 1
    assert resealed()


async def test_the_app_starts_without_auth_secret_key(database_at_head, monkeypatch):
    started, cancelled = asyncio.Event(), []

    async def run() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(reseal, "run", run)
    settings = Settings(
        database_url=os.environ["DATABASE_URL"], auth_secret_key=None, notification_sender=False,
        recording_sweeper=False, vault_reseal=True,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(started.wait(), timeout=5)
        assert not cancelled
    assert cancelled == [True]


async def test_the_lifespan_starts_no_reseal_when_off(database_at_head, monkeypatch):
    called = []

    async def run() -> None:
        called.append(True)

    monkeypatch.setattr(reseal, "run", run)
    app = create_app(Settings(database_url=os.environ["DATABASE_URL"], notification_sender=False, vault_reseal=False))
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.05)
    assert called == []
