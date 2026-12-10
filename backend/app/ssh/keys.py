"""The platform's SSH key as a caller holds it: the executor seals it in platform_ssh_keys, and a caller asks the vault
door for it at its first sign-in, then keeps it in memory for the life of the process. A door that does not answer is
asked again at the next sign-in. Its public half is readable by the API role, for authorized_keys. The commands key is
held by the executor alone, which opens it itself: no caller can ask for it."""

import asyncio

import asyncssh
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.vault.door import VaultUnavailable, door
from app.vault.models import PlatformSshKey

_held: asyncssh.SSHKey | None = None
_commands: asyncssh.SSHKey | None = None
_asking: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None


class KeyNotReady(RuntimeError):
    """No platform SSH key is stored yet: the executor makes it at its first start."""


def hold(key: asyncssh.SSHKey) -> None:
    """Keeps the key in memory: the executor holds the one it opened itself."""
    global _held
    _held = key


def forget() -> None:
    global _held
    _held = None


def hold_commands(key: asyncssh.SSHKey) -> None:
    """Keeps the commands key in memory: the executor holds the one it opened at its start."""
    global _commands
    _commands = key


def commands_key() -> asyncssh.SSHKey:
    """The held commands key. Raises KeyNotReady in any process but the executor's, which holds it from its start."""
    if _commands is None:
        raise KeyNotReady("The commands key is not held: only the executor signs in as a command account.")
    return _commands


def _lock() -> asyncio.Lock:
    """The ask's lock, one per event loop: a lock that once waited stays bound to its loop."""
    global _asking
    loop = asyncio.get_running_loop()
    if _asking is None or _asking[0] is not loop:
        _asking = (loop, asyncio.Lock())
    return _asking[1]


async def client_key() -> asyncssh.SSHKey:
    """The held key, else the one the vault door hands over, then held. Callers at once make one ask. Raises the
    door's VaultError, or VaultUnavailable for an answer that is not a key, and holds nothing then."""
    if _held is not None:
        return _held
    async with _lock():
        if _held is None:
            private, _ = await door().ssh_key()
            try:
                key = asyncssh.import_private_key(private.reveal())
            except (asyncssh.KeyImportError, ValueError):
                # An answer that is not a key is the door's failure; asyncssh's message stays out.
                raise VaultUnavailable("the vault door handed over no usable ssh-key") from None
            hold(key)
        return _held


async def public_key(session: AsyncSession) -> str:
    """The public key as one authorized_keys line: "ssh-ed25519 AAAA… megooitadmin"."""
    line = await _public_line(session, "platform")
    if line is None:
        raise KeyNotReady("The platform's SSH key is not made yet: the executor makes it at its first start.")
    return line


async def commands_public_key(session: AsyncSession) -> str | None:
    """The commands key as one authorized_keys line, for a command account: "ssh-ed25519 AAAA… megooitadmin-commands".
    None before the executor's first start made it."""
    return await _public_line(session, "commands")


async def _public_line(session: AsyncSession, purpose: str) -> str | None:
    query = select(PlatformSshKey.public_key).where(PlatformSshKey.purpose == purpose)
    return (await session.execute(query)).scalar_one_or_none()
