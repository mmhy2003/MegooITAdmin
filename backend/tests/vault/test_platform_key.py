"""The platform's SSH key on the executor's side: a fresh install makes one, an old key file is taken over (sealed,
proven by opening the stored copy, then deleted), and every other case of the design keeps what is there."""

import logging
from pathlib import Path

import asyncssh
import pytest
from auth_helpers import make_group, make_server
from conftest import owner_session
from executor_helpers import audit_rows
from security.test_secret_leak import forms
from sqlalchemy import text

from app.vault import keys, platform_key
from app.vault.platform_key import KeyFileError, Outcome, TakeoverFailed


@pytest.fixture(autouse=True)
async def no_platform_key(executor):
    # After the executor fixture, which stores this run's commands key.
    async with owner_session() as session:
        await session.execute(text("DELETE FROM platform_ssh_keys"))
        await session.commit()


@pytest.fixture
def master_key(executor):
    return keys.load_key_file()


def write_key(path: Path, mode: int = 0o600) -> asyncssh.SSHKey:
    key = asyncssh.generate_private_key("ssh-ed25519", comment="old")
    path.write_bytes(key.export_private_key("openssh"))
    path.chmod(mode)
    return key


async def stored_rows() -> list:
    async with owner_session() as session:
        return list(await session.execute(text("SELECT id, public_key, origin, purpose FROM platform_ssh_keys")))


async def test_a_fresh_install_makes_a_key_and_records_created(executor_sessions, master_key, tmp_path):
    outcome, fp = await platform_key.ensure(executor_sessions, master_key, tmp_path / "id_ed25519")

    assert outcome is Outcome.CREATED
    assert fp.startswith("SHA256:")
    [row] = await stored_rows()
    assert row.origin == "created"
    assert row.public_key.endswith(" megooitadmin")
    [event] = await audit_rows(platform_key.CREATED)
    assert event.result_detail == {"fingerprint": fp, "purpose": "platform"}
    assert event.target_id == str(row.id)
    async with executor_sessions() as session:
        private, public_line = await platform_key.open_key(session, master_key)
    assert platform_key.fingerprint(asyncssh.import_private_key(private)) == fp
    assert public_line == row.public_key


async def test_a_row_and_no_file_changes_nothing(executor_sessions, master_key, tmp_path):
    path = tmp_path / "id_ed25519"
    _, fp = await platform_key.ensure(executor_sessions, master_key, path)
    before = await stored_rows()

    assert await platform_key.ensure(executor_sessions, master_key, path) == (Outcome.PRESENT, fp)

    assert await stored_rows() == before
    assert len(await audit_rows(platform_key.CREATED)) == 1


async def test_a_file_is_taken_over_proven_and_deleted(executor_sessions, master_key, tmp_path):
    path = tmp_path / "id_ed25519"
    key = write_key(path)
    file_bytes = path.read_bytes()

    outcome, fp = await platform_key.ensure(executor_sessions, master_key, path)

    assert outcome is Outcome.TAKEN_OVER
    assert fp == key.get_fingerprint("sha256")
    assert not path.exists()
    async with executor_sessions() as session:
        private, public_line = await platform_key.open_key(session, master_key)
    assert private == file_bytes
    assert public_line == key.export_public_key("openssh").decode().strip()
    [row] = await stored_rows()
    assert row.origin == "taken_over"
    [event] = await audit_rows(platform_key.TAKEN_OVER)
    assert event.result_detail == {"fingerprint": fp}
    assert event.target_id == str(row.id)
    assert await audit_rows(platform_key.CREATED) == []


async def test_a_failed_proof_leaves_the_file_and_no_row(
    executor_sessions, master_key, tmp_path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "id_ed25519"
    write_key(path)
    other = asyncssh.generate_private_key("ssh-ed25519").export_private_key("openssh")

    async def open_other(session, key):
        return other, "ssh-ed25519 AAAA other"

    monkeypatch.setattr(platform_key, "open_key", open_other)

    with pytest.raises(TakeoverFailed) as raised:
        await platform_key.ensure(executor_sessions, master_key, path)

    assert str(raised.value) == (
        f"The takeover of {path} failed: the vault's copy did not match. The file was kept."
    )
    assert path.exists()
    assert await stored_rows() == []
    assert await audit_rows(platform_key.TAKEN_OVER) == []


async def test_a_row_and_the_same_file_deletes_the_file(executor_sessions, master_key, tmp_path):
    path = tmp_path / "id_ed25519"
    write_key(path)
    file_bytes = path.read_bytes()
    async with executor_sessions() as session:
        key = asyncssh.import_private_key(file_bytes)
        await platform_key.store(session, file_bytes, key.export_public_key("openssh").decode().strip(), "taken_over")
        await session.commit()

    outcome, fp = await platform_key.ensure(executor_sessions, master_key, path)

    assert (outcome, fp) == (Outcome.FILE_REMOVED, key.get_fingerprint("sha256"))
    assert not path.exists()
    assert len(await stored_rows()) == 1
    assert await audit_rows(platform_key.TAKEN_OVER) == []


async def test_a_row_and_another_file_keeps_both_and_warns(
    executor_sessions, master_key, tmp_path, caplog: pytest.LogCaptureFixture
):
    path = tmp_path / "id_ed25519"
    _, stored_fp = await platform_key.ensure(executor_sessions, master_key, path)
    other = write_key(path)
    file_bytes = path.read_bytes()
    before = await stored_rows()

    with caplog.at_level(logging.WARNING, logger="app.vault.platform_key"):
        outcome, fp = await platform_key.ensure(executor_sessions, master_key, path)

    assert (outcome, fp) == (Outcome.CONFLICT, stored_fp)
    assert path.read_bytes() == file_bytes
    assert await stored_rows() == before
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    message = warning.getMessage()
    assert str(path) in message
    assert stored_fp in message and other.get_fingerprint("sha256") in message
    for form in forms(file_bytes):
        assert form not in message


async def test_a_file_readable_by_others_is_refused(executor_sessions, master_key, tmp_path):
    path = tmp_path / "id_ed25519"
    write_key(path, 0o644)

    with pytest.raises(KeyFileError) as raised:
        await platform_key.ensure(executor_sessions, master_key, path)

    assert str(raised.value) == (
        f"The platform's SSH key {path} is readable by others (mode 644). Run chmod 600 on it."
    )
    assert path.exists()
    assert await stored_rows() == []


async def test_a_directory_is_refused(executor_sessions, master_key, tmp_path):
    path = tmp_path / "id_ed25519"
    path.mkdir(mode=0o700)

    with pytest.raises(KeyFileError) as raised:
        await platform_key.ensure(executor_sessions, master_key, path)

    assert str(raised.value) == f"{path} is not a file"
    assert await stored_rows() == []


async def test_the_events_hold_no_key_material(executor_sessions, master_key, tmp_path):
    path = tmp_path / "id_ed25519"
    write_key(path)
    taken_over = path.read_bytes()
    await platform_key.ensure(executor_sessions, master_key, path)
    async with owner_session() as session:
        await session.execute(text("DELETE FROM platform_ssh_keys"))
        await session.commit()
    await platform_key.ensure(executor_sessions, master_key, path)
    async with executor_sessions() as session:
        created, _ = await platform_key.open_key(session, master_key)

    async with owner_session() as session:
        rows = [str(tuple(row)) for row in await session.execute(text("SELECT * FROM audit_log"))]
    assert len(await audit_rows(platform_key.CREATED)) == len(await audit_rows(platform_key.TAKEN_OVER)) == 1
    for private in (taken_over, created):
        for form in forms(private):
            assert not any(form in row for row in rows)


async def test_a_new_key_on_an_instance_with_servers_logs_that_every_server_needs_it(
    executor_sessions, master_key, tmp_path, caplog: pytest.LogCaptureFixture
):
    group = await make_group("restored-group")
    await make_server(group.id, "restored")

    with caplog.at_level(logging.WARNING, logger="app.vault.platform_key"):
        outcome, fp = await platform_key.ensure(executor_sessions, master_key, tmp_path / "id_ed25519")

    assert outcome is Outcome.CREATED
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "every server" in warning.getMessage()
    assert fp in warning.getMessage()


async def test_the_commands_key_is_made_once_then_present(executor_sessions, master_key):
    outcome, fp = await platform_key.ensure_commands_key(executor_sessions)

    assert outcome is Outcome.CREATED
    [row] = await stored_rows()
    assert (row.origin, row.purpose) == ("created", "commands")
    assert row.public_key.endswith(" megooitadmin-commands")
    [event] = await audit_rows(platform_key.CREATED)
    assert event.result_detail == {"fingerprint": fp, "purpose": "commands"}
    assert event.target_id == str(row.id)
    async with executor_sessions() as session:
        private = await platform_key.open_commands_key(session, master_key)
    assert platform_key.fingerprint(asyncssh.import_private_key(private)) == fp

    assert await platform_key.ensure_commands_key(executor_sessions) == (Outcome.PRESENT, fp)
    assert len(await stored_rows()) == 1
    assert len(await audit_rows(platform_key.CREATED)) == 1


async def test_the_platform_key_and_the_commands_key_are_two_rows(executor_sessions, master_key, tmp_path):
    _, commands_fp = await platform_key.ensure_commands_key(executor_sessions)

    # A commands row alone is no platform key: a fresh install still makes one.
    outcome, platform_fp = await platform_key.ensure(executor_sessions, master_key, tmp_path / "id_ed25519")

    assert outcome is Outcome.CREATED
    assert platform_fp != commands_fp
    assert sorted(row.purpose for row in await stored_rows()) == ["commands", "platform"]
    async with executor_sessions() as session:
        platform_private, platform_line = await platform_key.open_key(session, master_key)
        commands_private = await platform_key.open_commands_key(session, master_key)
        assert (await platform_key.read_sealed(session)).purpose == "platform"
    assert platform_key.fingerprint(asyncssh.import_private_key(platform_private)) == platform_fp
    assert platform_line.endswith(" megooitadmin")
    assert platform_key.fingerprint(asyncssh.import_private_key(commands_private)) == commands_fp
    assert await platform_key.ensure(executor_sessions, master_key, tmp_path / "id_ed25519") == (
        Outcome.PRESENT,
        platform_fp,
    )
    assert await platform_key.ensure_commands_key(executor_sessions) == (Outcome.PRESENT, commands_fp)


async def test_no_commands_key_cannot_be_opened(executor_sessions, master_key, tmp_path):
    await platform_key.ensure(executor_sessions, master_key, tmp_path / "id_ed25519")

    async with executor_sessions() as session:
        with pytest.raises(platform_key.PlatformKeyMissing):
            await platform_key.open_commands_key(session, master_key)
