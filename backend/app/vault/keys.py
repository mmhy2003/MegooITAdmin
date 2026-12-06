"""The master key on the executor: its private half in a file only the owner can read (0600), made once and never
replaced, and its public half in vault_keys, which only the executor's role may add to. The API seals with that public
half; the executor opens with the file."""

import hmac
import os
import stat
from enum import StrEnum
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.events import Actor, Event, Target
from app.audit.writer import record
from app.core.config import get_settings
from app.vault.crypto import (
    ALGORITHM,
    MasterKey,
    VaultError,
    fingerprint,
    generate_master_key,
    load_private_half,
    private_half_bytes,
)
from app.vault.models import VaultKey

VAULT_KEY_REGISTERED = "vault.key.registered"
_ONE_ACTIVE = "vault_keys_one_active_idx"


class MasterKeyFileError(VaultError):
    """The key file is missing, not a file, readable by others or damaged."""


class NoMasterKey(VaultError):
    """No active vault_keys row."""


class MasterKeyMismatch(VaultError):
    """The key file and the active vault_keys row are different keys."""


class InitResult(StrEnum):
    CREATED = "created"
    REGISTERED = "registered"
    CONFIRMED = "confirmed"


def key_path() -> Path:
    return Path(get_settings().vault_master_key_file)


def create_key_file(path: Path) -> MasterKey:
    """Makes a new key in a new file. An existing file raises FileExistsError: a key is never replaced."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = generate_master_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(private_half_bytes(key))
        file.flush()
        os.fsync(file.fileno())
    return key


def load_key_file(path: Path | None = None) -> MasterKey:
    path = path or key_path()
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        raise MasterKeyFileError(
            f"The vault's master key {path} is missing. Restore it from its backup: without it no stored secret can be "
            "opened."
        ) from None
    # The checks read the open file, not the path, so the file checked is the file read.
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise MasterKeyFileError(f"{path} is not a file")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        os.close(fd)
        raise MasterKeyFileError(
            f"The vault's master key {path} is readable by others (mode {mode:o}). Run chmod 600 on it."
        )
    with os.fdopen(fd, "rb") as file:
        data = file.read()
    try:
        return load_private_half(data)
    except ValueError:
        raise MasterKeyFileError(f"The vault's master key {path} is damaged.") from None


async def active_key(session: AsyncSession) -> VaultKey | None:
    return (await session.execute(select(VaultKey).where(VaultKey.retired_at.is_(None)))).scalar_one_or_none()


async def register(session: AsyncSession, key: MasterKey) -> VaultKey:
    """Adds the key's public half as the active key, with its audit event. Never commits."""
    public = key.public_half()
    row = VaultKey(algorithm=ALGORITHM, public_key=public)
    session.add(row)
    await session.flush()
    await record(
        session,
        Event(
            action=VAULT_KEY_REGISTERED,
            actor=Actor.system("executor"),
            target=Target(type="vault_key", id=str(row.id)),
            result_detail={"algorithm": ALGORITHM, "fingerprint": fingerprint(public)},
        ),
    )
    return row


async def init_key(session: AsyncSession, path: Path | None = None) -> tuple[InitResult, str]:
    """Makes sure the key file and the active vault_keys row hold the same key, making or registering it if needed.
    Returns the result and the key's fingerprint. Never commits, and never replaces a file."""
    path = path or key_path()
    active = await active_key(session)
    if os.path.lexists(path):
        key, result = load_key_file(path), InitResult.REGISTERED
    elif active is not None:
        raise MasterKeyFileError(
            f"A master key is registered (fingerprint {fingerprint(active.public_key)}) but {path} is missing. "
            "Restore the file from its backup; a new key would leave every stored secret unreadable."
        )
    else:
        key, result = create_key_file(path), InitResult.CREATED
    public = key.public_half()
    if active is None:
        try:
            async with session.begin_nested():
                await register(session, key)
            return result, fingerprint(public)
        except IntegrityError as exc:
            if _ONE_ACTIVE not in str(exc.orig):
                raise
            # Another executor registered a key first: this file has to be that key.
            active = await active_key(session)
    if not hmac.compare_digest(active.public_key, public):
        raise MasterKeyMismatch(
            f"The vault's master key {path} (fingerprint {fingerprint(public)}) is not the registered one "
            f"(fingerprint {fingerprint(active.public_key)})."
        )
    return InitResult.CONFIRMED, fingerprint(public)
