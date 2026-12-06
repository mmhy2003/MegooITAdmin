"""The master key's file on the executor (0600, made once) and its public half in vault_keys, registered by the
executor's role with an audit event that holds no key material."""

import os
import stat
from pathlib import Path

import pytest
from conftest import owner_session
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.db import SessionLocal
from app.vault.crypto import ALGORITHM, fingerprint, generate_master_key, private_half_bytes
from app.vault.keys import (
    VAULT_KEY_REGISTERED,
    InitResult,
    MasterKeyFileError,
    MasterKeyMismatch,
    create_key_file,
    init_key,
    load_key_file,
    register,
)

INSUFFICIENT_PRIVILEGE = "42501"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# The file


def test_the_file_is_made_once_with_mode_0600(tmp_path):
    path = tmp_path / "vault" / "master.key"
    key = create_key_file(path)
    assert mode(path) == 0o600
    assert mode(path.parent) == 0o700
    assert load_key_file(path).public_half() == key.public_half()
    with pytest.raises(FileExistsError):
        create_key_file(path)
    assert load_key_file(path).public_half() == key.public_half()


def test_a_file_readable_by_others_is_refused(tmp_path):
    path = tmp_path / "master.key"
    create_key_file(path)
    path.chmod(0o644)
    with pytest.raises(MasterKeyFileError) as exc:
        load_key_file(path)
    assert "chmod 600" in str(exc.value)
    assert str(path) in str(exc.value)


def test_a_directory_is_refused(tmp_path):
    path = tmp_path / "master.key"
    path.mkdir(mode=0o700)
    with pytest.raises(MasterKeyFileError, match="is not a file"):
        load_key_file(path)


def test_a_missing_file_is_refused(tmp_path):
    path = tmp_path / "master.key"
    with pytest.raises(MasterKeyFileError) as exc:
        load_key_file(path)
    assert "Restore it from its backup" in str(exc.value)
    assert str(path) in str(exc.value)


def test_a_damaged_file_is_refused(tmp_path):
    path = tmp_path / "master.key"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, os.urandom(10))
    os.close(fd)
    with pytest.raises(MasterKeyFileError, match="is damaged"):
        load_key_file(path)


# The registered public half


async def init(executor_sessions, path: Path) -> tuple[InitResult, str]:
    async with executor_sessions() as session:
        result = await init_key(session, path)
        await session.commit()
        return result


async def registered_keys() -> list[bytes]:
    async with owner_session() as session:
        rows = await session.execute(text("SELECT public_key FROM vault_keys WHERE retired_at IS NULL"))
        return list(rows.scalars())


async def register_as_executor(executor_sessions, key) -> None:
    async with executor_sessions() as session:
        await register(session, key)
        await session.commit()


@pytest.mark.usefixtures("clean_vault")
async def test_no_file_and_no_key_creates_and_registers(executor_sessions, tmp_path):
    path = tmp_path / "vault" / "master.key"
    result, fp = await init(executor_sessions, path)
    assert result == InitResult.CREATED
    assert mode(path) == 0o600
    public = load_key_file(path).public_half()
    assert await registered_keys() == [public]
    assert fp == fingerprint(public)


@pytest.mark.usefixtures("clean_vault")
async def test_a_file_and_no_key_registers_the_files_key(executor_sessions, tmp_path):
    path = tmp_path / "master.key"
    key = create_key_file(path)
    result, fp = await init(executor_sessions, path)
    assert result == InitResult.REGISTERED
    assert await registered_keys() == [key.public_half()]
    assert fp == fingerprint(key.public_half())


@pytest.mark.usefixtures("clean_vault")
async def test_a_file_and_its_key_are_confirmed(executor_sessions, tmp_path):
    path = tmp_path / "master.key"
    await init(executor_sessions, path)
    result, fp = await init(executor_sessions, path)
    public = load_key_file(path).public_half()
    assert result == InitResult.CONFIRMED
    assert fp == fingerprint(public)
    assert await registered_keys() == [public]


@pytest.mark.usefixtures("clean_vault")
async def test_a_file_and_another_key_are_refused(executor_sessions, tmp_path):
    registered = generate_master_key()
    await register_as_executor(executor_sessions, registered)
    path = tmp_path / "master.key"
    other = create_key_file(path)
    with pytest.raises(MasterKeyMismatch) as exc:
        await init(executor_sessions, path)
    assert fingerprint(registered.public_half()) in str(exc.value)
    assert fingerprint(other.public_half()) in str(exc.value)
    assert await registered_keys() == [registered.public_half()]


@pytest.mark.usefixtures("clean_vault")
async def test_a_key_and_no_file_is_refused_and_makes_no_file(executor_sessions, tmp_path):
    registered = generate_master_key()
    await register_as_executor(executor_sessions, registered)
    path = tmp_path / "vault" / "master.key"
    with pytest.raises(MasterKeyFileError) as exc:
        await init(executor_sessions, path)
    assert "Restore the file from its backup" in str(exc.value)
    assert fingerprint(registered.public_half()) in str(exc.value)
    assert not path.exists()
    assert not path.parent.exists()


@pytest.mark.usefixtures("clean_vault")
async def test_a_second_active_key_is_refused_by_the_database(executor_sessions):
    await register_as_executor(executor_sessions, generate_master_key())
    async with owner_session() as session:
        with pytest.raises(IntegrityError) as exc:
            await session.execute(
                text("INSERT INTO vault_keys (id, algorithm, public_key) VALUES (gen_random_uuid(), :alg, :key)"),
                {"alg": ALGORITHM, "key": generate_master_key().public_half()},
            )
    assert "vault_keys_one_active_idx" in str(exc.value.orig)


@pytest.mark.usefixtures("clean_vault")
async def test_registering_writes_the_audit_event_without_key_material(executor_sessions, tmp_path):
    path = tmp_path / "master.key"
    await init(executor_sessions, path)
    file_bytes = path.read_bytes()
    public = load_key_file(path).public_half()
    async with owner_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT a.action, a.actor_type, a.actor_name, a.target_type, a.target_id, a.result_detail,"
                    " a::text AS whole FROM audit_log a"
                )
            )
        ).all()
        key_id = (await session.execute(text("SELECT id::text FROM vault_keys"))).scalar_one()
    assert len(rows) == 1
    row = rows[0]
    assert row.action == VAULT_KEY_REGISTERED
    assert (row.actor_type, row.actor_name) == ("system", "executor")
    assert (row.target_type, row.target_id) == ("vault_key", key_id)
    assert row.result_detail == {"algorithm": ALGORITHM, "fingerprint": fingerprint(public)}
    assert public.hex() not in row.whole
    assert file_bytes.hex() not in row.whole
    assert private_half_bytes(load_key_file(path)).hex() not in row.whole


@pytest.mark.usefixtures("clean_vault")
async def test_the_api_role_cannot_register_a_key():
    async with SessionLocal() as session:
        with pytest.raises(DBAPIError) as exc:
            await session.execute(
                text("INSERT INTO vault_keys (id, algorithm, public_key) VALUES (gen_random_uuid(), :alg, :key)"),
                {"alg": ALGORITHM, "key": generate_master_key().public_half()},
            )
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE
    assert await registered_keys() == []
