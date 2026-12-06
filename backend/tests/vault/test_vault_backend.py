"""The SecretBackend's PostgreSQL store: the API role seals a value with the registered public half and can never read
it back; the executor's role opens it with the private half from its file."""

from uuid import UUID

import pytest
from conftest import owner_session
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from vault_helpers import make_secret, register_test_key

from app.core.db import SessionLocal
from app.vault.backend import DatabaseSecretBackend, NoPrivateKey, SecretBackend, SecretNotFound
from app.vault.crypto import MAX_VALUE_SIZE, ValueTooLarge, ValueUndecryptable, generate_master_key
from app.vault.keys import NoMasterKey
from app.vault.models import SealedValue
from app.vault.value import SecretValue

pytestmark = pytest.mark.usefixtures("clean_vault")

INSUFFICIENT_PRIVILEGE = "42501"


async def put_as_api(secret_id: UUID, value: bytes) -> None:
    async with SessionLocal() as session:
        await DatabaseSecretBackend(session).put(secret_id, SecretValue(value))
        await session.commit()


async def get_as_executor(executor_sessions, key, secret_id: UUID) -> SecretValue:
    async with executor_sessions() as session:
        return await DatabaseSecretBackend(session, private_half=key).get(secret_id)


async def stored(secret_id: UUID):
    """The secret's value row, read as the owner, or None."""
    async with owner_session() as session:
        return (
            await session.execute(
                text("SELECT vault_key_id, wrapped_key, ciphertext FROM secret_values WHERE secret_id = :id"),
                {"id": secret_id},
            )
        ).one_or_none()


async def active_key_id() -> UUID:
    async with owner_session() as session:
        return (await session.execute(text("SELECT id FROM vault_keys WHERE retired_at IS NULL"))).scalar_one()


async def test_the_api_role_stores_a_value_and_the_executor_opens_it(executor_sessions):
    key = await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, b"correct horse battery staple")
    assert await get_as_executor(executor_sessions, key, secret) == SecretValue(b"correct horse battery staple")
    row = await stored(secret)
    assert row.vault_key_id == await active_key_id()
    assert b"correct horse" not in row.ciphertext


async def test_put_replaces_the_value_with_a_new_data_key(executor_sessions):
    key = await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, b"first")
    first = await stored(secret)
    await put_as_api(secret, b"second")
    second = await stored(secret)
    assert second.wrapped_key != first.wrapped_key
    assert second.ciphertext != first.ciphertext
    assert await get_as_executor(executor_sessions, key, secret) == SecretValue(b"second")


async def test_get_on_the_api_side_is_refused_before_any_query(monkeypatch):
    secret = await make_secret("DB_BACKUP_PASSWORD")
    async with SessionLocal() as session:

        async def no_query(*args, **kwargs):
            raise AssertionError("a query ran")

        monkeypatch.setattr(session, "execute", no_query)
        with pytest.raises(NoPrivateKey):
            await DatabaseSecretBackend(session).get(secret)


async def test_the_api_role_cannot_select_the_encrypted_columns():
    await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, b"value")
    async with SessionLocal() as session:
        with pytest.raises(DBAPIError) as exc:
            await session.execute(select(SealedValue))
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


async def test_put_without_a_master_key_raises_no_master_key_and_stores_nothing():
    secret = await make_secret("DB_BACKUP_PASSWORD")
    with pytest.raises(NoMasterKey, match="init-key"):
        await put_as_api(secret, b"value")
    assert await stored(secret) is None


async def test_get_of_a_secret_without_a_value_raises_secret_not_found(executor_sessions):
    key = await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    with pytest.raises(SecretNotFound):
        await get_as_executor(executor_sessions, key, secret)


async def test_a_deleted_secret_takes_its_value():
    await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, b"value")
    async with SessionLocal() as session:
        await session.execute(text("DELETE FROM secrets WHERE id = :id"), {"id": secret})
        assert await DatabaseSecretBackend(session).delete(secret) is None
        await session.commit()
    assert await stored(secret) is None


async def test_a_value_over_64_kib_is_refused_before_any_write():
    await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    with pytest.raises(ValueTooLarge):
        await put_as_api(secret, b"x" * (MAX_VALUE_SIZE + 1))
    assert await stored(secret) is None


async def test_another_master_key_cannot_open(executor_sessions):
    await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, b"value")
    with pytest.raises(ValueUndecryptable):
        await get_as_executor(executor_sessions, generate_master_key(), secret)


async def test_database_secret_backend_is_a_secret_backend():
    async with SessionLocal() as session:
        backend: SecretBackend = DatabaseSecretBackend(session)
        for method in ("put", "get", "delete"):
            assert hasattr(backend, method)
