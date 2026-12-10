"""The platform's SSH key on the executor's side: one Ed25519 key, sealed in platform_ssh_keys. The executor makes it
at a fresh install's first start, or takes over the old key file: it stores the file's bytes, proves the stored copy
opens to the same bytes, and only then deletes the file. Beside it, the executor makes the commands key, which signs
in as a command account and which no vault door call hands out. Nothing here logs or raises with key material."""

import hmac
import logging
import stat
import uuid
from enum import StrEnum
from pathlib import Path

import asyncssh
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import record
from app.executor import audit
from app.inventory.models import Server
from app.vault import crypto, sealing
from app.vault.crypto import MasterKey, VaultError
from app.vault.models import PlatformSshKey

logger = logging.getLogger(__name__)

PURPOSE = "ssh-key"
CREATED, TAKEN_OVER = audit.SSH_KEY_CREATED, audit.SSH_KEY_TAKEN_OVER
KEY_COMMENT = "megooitadmin"
COMMANDS_KEY_COMMENT = "megooitadmin-commands"


class KeyFileError(VaultError):
    """The old key file is not a file, or is readable by others."""


class TakeoverFailed(VaultError):
    """The stored copy of the old key file did not open to the file's bytes: the row is gone, the file kept."""


class PlatformKeyMissing(VaultError):
    """No platform SSH key (or no commands key) is stored yet."""


class Outcome(StrEnum):
    PRESENT = "present"
    CREATED = "created"
    TAKEN_OVER = "taken_over"
    FILE_REMOVED = "file_removed"
    CONFLICT = "conflict"


def check_key_file(path: Path) -> None:
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise KeyFileError(f"{path} is not a file")
    mode = stat.S_IMODE(status.st_mode)
    if mode & 0o077:
        raise KeyFileError(
            f"The platform's SSH key {path} is readable by others (mode {mode:o}). Run chmod 600 on it."
        )


def fingerprint(key: asyncssh.SSHKey) -> str:
    return key.get_fingerprint("sha256")


def _public_line(key: asyncssh.SSHKey) -> str:
    """One authorized_keys line: "ssh-ed25519 AAAA… megooitadmin"."""
    return key.export_public_key("openssh").decode().strip()


async def store(
    session: AsyncSession, private_openssh: bytes, public_line: str, origin: str, *, purpose: str = "platform"
) -> uuid.UUID:
    """Seals the key to the row's own ID and adds the row. Flushes; never commits."""
    row_id = uuid.uuid4()
    sealed = await sealing.seal_value(session, PURPOSE, row_id, private_openssh)
    session.add(PlatformSshKey(id=row_id, public_key=public_line, sealed=sealed, origin=origin, purpose=purpose))
    await session.flush()
    return row_id


async def read_sealed(session: AsyncSession, purpose: str = "platform") -> PlatformSshKey | None:
    return (await session.execute(select(PlatformSshKey).where(PlatformSshKey.purpose == purpose))).scalar_one_or_none()


async def open_key(session: AsyncSession, master_key: MasterKey) -> tuple[bytes, str]:
    """The private key as OpenSSH bytes, and its public line."""
    row = await read_sealed(session)
    if row is None:
        raise PlatformKeyMissing("no platform SSH key is stored")
    return crypto.open_blob(master_key, PURPOSE, str(row.id), row.sealed), row.public_key


async def open_commands_key(session: AsyncSession, master_key: MasterKey) -> bytes:
    """The commands key's private half as OpenSSH bytes, for the executor alone."""
    row = await read_sealed(session, "commands")
    if row is None:
        raise PlatformKeyMissing("no commands key is stored")
    return crypto.open_blob(master_key, PURPOSE, str(row.id), row.sealed)


async def ensure_commands_key(sessions: async_sessionmaker[AsyncSession]) -> tuple[Outcome, str]:
    """Makes the commands key at the executor's first start, or finds it stored. Returns the outcome and the
    fingerprint. No file is ever taken over: the commands key was never on disk."""
    async with sessions() as session:
        row = await read_sealed(session, "commands")
    if row is not None:
        return Outcome.PRESENT, fingerprint(asyncssh.import_public_key(row.public_key))
    key = asyncssh.generate_private_key("ssh-ed25519", comment=COMMANDS_KEY_COMMENT)
    fp = fingerprint(key)
    async with sessions() as session:
        private = key.export_private_key("openssh")
        row_id = await store(session, private, _public_line(key), "created", purpose="commands")
        # record() last: it holds the audit chain lock until the commit.
        await record(session, audit.ssh_key_created(row_id, fp, purpose="commands"))
        await session.commit()
    return Outcome.CREATED, fp


async def ensure(
    sessions: async_sessionmaker[AsyncSession], master_key: MasterKey, path: Path
) -> tuple[Outcome, str]:
    """The five cases of the takeover, at the executor's start. Returns the outcome and the stored key's
    fingerprint."""
    async with sessions() as session:
        row = await read_sealed(session)
    if path.exists():
        check_key_file(path)
        if row is None:
            return await _take_over(sessions, master_key, path)
        return _compare(row, path)
    if row is not None:
        return Outcome.PRESENT, fingerprint(asyncssh.import_public_key(row.public_key))
    return await _create(sessions)


async def _create(sessions: async_sessionmaker[AsyncSession]) -> tuple[Outcome, str]:
    key = asyncssh.generate_private_key("ssh-ed25519", comment=KEY_COMMENT)
    fp = fingerprint(key)
    async with sessions() as session:
        row_id = await store(session, key.export_private_key("openssh"), _public_line(key), "created")
        servers = (await session.execute(select(func.count()).select_from(Server))).scalar_one()
        # record() last: it holds the audit chain lock until the commit.
        await record(session, audit.ssh_key_created(row_id, fp))
        await session.commit()
    if servers:
        logger.warning(
            "A new platform SSH key %s was made while %d servers are registered: every server needs its public key.",
            fp,
            servers,
        )
    return Outcome.CREATED, fp


async def _take_over(
    sessions: async_sessionmaker[AsyncSession], master_key: MasterKey, path: Path
) -> tuple[Outcome, str]:
    file_bytes = path.read_bytes()
    key = asyncssh.import_private_key(file_bytes)
    fp = fingerprint(key)
    async with sessions() as session:
        row_id = await store(session, file_bytes, _public_line(key), "taken_over")
        await session.commit()
    async with sessions() as session:
        try:
            opened, _ = await open_key(session, master_key)
            proven = hmac.compare_digest(opened, file_bytes)
        except VaultError:
            proven = False
    if not proven:
        async with sessions() as session:
            await session.execute(delete(PlatformSshKey).where(PlatformSshKey.id == row_id))
            await session.commit()
        raise TakeoverFailed(f"The takeover of {path} failed: the vault's copy did not match. The file was kept.")
    path.unlink()
    async with sessions() as session:
        await record(session, audit.ssh_key_taken_over(row_id, fp))
        await session.commit()
    logger.info("The platform SSH key %s was taken over from %s, and the file deleted.", fp, path)
    return Outcome.TAKEN_OVER, fp


def _compare(row: PlatformSshKey, path: Path) -> tuple[Outcome, str]:
    """A row and a file: the same key is a takeover stopped before its delete; another key is kept, with a warning."""
    stored = asyncssh.import_public_key(row.public_key)
    found = asyncssh.import_private_key(path.read_bytes())
    if hmac.compare_digest(stored.public_data, found.public_data):
        path.unlink()
        logger.info("The platform SSH key file %s held the stored key %s, and was deleted.", path, fingerprint(stored))
        return Outcome.FILE_REMOVED, fingerprint(stored)
    logger.warning(
        "The platform SSH key file %s holds another key (%s) than the stored one (%s). Both are kept: the stored key "
        "is used. Delete the file once its key is no longer needed.",
        path,
        fingerprint(found),
        fingerprint(stored),
    )
    return Outcome.CONFLICT, fingerprint(stored)
