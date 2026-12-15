"""The audit export signing key on the executor's side: the executor makes one Ed25519 key at its first start, sealed
to its own row, and signs with the newest key. The API reads only the public half of every key."""

import pytest
from auth_helpers import events
from conftest import owner_session
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import text

from app.core.db import SessionLocal
from app.vault import crypto, export_key, keys
from app.vault.platform_key import Outcome


@pytest.fixture(autouse=True)
async def no_export_key(executor):
    async with owner_session() as session:
        await session.execute(text("DELETE FROM audit_export_keys"))
        await session.commit()


async def stored_rows() -> list:
    async with owner_session() as session:
        return list(await session.execute(text("SELECT id, public_key FROM audit_export_keys")))


async def test_ensure_makes_the_key_once_and_records_its_event(executor_sessions):
    outcome, fp = await export_key.ensure(executor_sessions)

    assert outcome is Outcome.CREATED
    assert fp.startswith("SHA256:")
    assert await export_key.ensure(executor_sessions) == (Outcome.PRESENT, fp)
    [row] = await stored_rows()
    assert len(row.public_key) == 32
    assert export_key.fingerprint(row.public_key) == fp
    [event] = await events("audit.export_key_created")
    assert event.actor_name == "executor"
    assert event.target_type == "audit_export_key"
    assert event.target_id == str(row.id)
    assert event.result_detail == {"key_id": str(row.id), "fingerprint": fp}


async def test_the_sealed_blob_opens_only_as_this_purpose_and_row(executor_sessions):
    await export_key.ensure(executor_sessions)
    async with executor_sessions() as session:
        row = await export_key.active(session)
    master_key = keys.load_key_file()

    private = crypto.open_blob(master_key, "audit-export-key", str(row.id), row.sealed)

    assert len(private) == 32
    assert Ed25519PrivateKey.from_private_bytes(private).public_key().public_bytes_raw() == row.public_key
    with pytest.raises(crypto.ValueUndecryptable):
        crypto.open_blob(master_key, "audit-export-key", "00000000-0000-0000-0000-000000000000", row.sealed)
    with pytest.raises(crypto.ValueUndecryptable):
        crypto.open_blob(master_key, "ssh-key", str(row.id), row.sealed)


async def test_sign_signs_with_the_active_key(executor_sessions):
    await export_key.ensure(executor_sessions)
    async with executor_sessions() as session:
        row = await export_key.active(session)

    signature = export_key.sign(row, keys.load_key_file(), b"x")

    Ed25519PublicKey.from_public_bytes(row.public_key).verify(signature, b"x")


async def test_the_newest_key_is_active_and_every_key_is_listed(executor_sessions):
    async with executor_sessions() as session:
        older = await export_key.store(session, Ed25519PrivateKey.generate())
        await session.commit()
    async with owner_session() as session:
        await session.execute(
            text("UPDATE audit_export_keys SET created_at = now() - interval '1 day' WHERE id = :id"), {"id": older}
        )
        await session.commit()
    async with executor_sessions() as session:
        newer = await export_key.store(session, Ed25519PrivateKey.generate())
        await session.commit()

    async with executor_sessions() as session:
        assert (await export_key.active(session)).id == newer
    async with SessionLocal() as session:
        assert (await export_key.active_public(session)).id == newer
        listed = await export_key.public_keys(session)
    assert set(listed) == {older, newer}
    assert all(len(raw) == 32 for raw in listed.values())


async def test_active_public_reads_only_the_granted_columns(executor_sessions):
    _, fp = await export_key.ensure(executor_sessions)

    async with SessionLocal() as session:
        key = await export_key.active_public(session)

    assert export_key.fingerprint(key.public_key) == fp
    assert key.created_at is not None
    assert export_key.public_pem(key.public_key).startswith("-----BEGIN PUBLIC KEY-----\n")
