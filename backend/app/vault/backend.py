"""Where values are kept: the SecretBackend interface, so an external secret manager can replace the built-in store
later (PRD §10.1), and its PostgreSQL store. Anyone can put a value, sealed to the registered public half; only a
process that holds the private half, the executor, gets one back."""

from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.vault import crypto, keys
from app.vault.crypto import MasterKey, VaultError
from app.vault.models import SealedValue
from app.vault.value import SecretValue


class SecretNotFound(VaultError):
    """The secret has no stored value."""


class NoPrivateKey(VaultError):
    """This process holds no private half, so it cannot open a value."""


class SecretBackend(Protocol):
    async def put(self, secret_id: UUID, value: SecretValue) -> None:
        """Stores the secret's value, or replaces it."""

    async def get(self, secret_id: UUID) -> SecretValue:
        """The secret's value: for the executor only."""

    async def delete(self, secret_id: UUID) -> None:
        """Removes the secret's value."""


class DatabaseSecretBackend:
    """Values in secret_values, through the caller's session. It never commits."""

    def __init__(self, session: AsyncSession, private_half: MasterKey | None = None) -> None:
        self._session = session
        self._private_half = private_half

    async def put(self, secret_id: UUID, value: SecretValue) -> None:
        active = await keys.active_key(self._session)
        if active is None:
            raise keys.NoMasterKey("no master key is registered: run python -m app.vault.cli init-key on the executor")
        wrapped, ciphertext = crypto.seal(crypto.load_public_half(active.public_key), secret_id, value.reveal())
        sealed = {"vault_key_id": active.id, "wrapped_key": wrapped, "ciphertext": ciphertext}
        # Bound values, never excluded.*: reading EXCLUDED needs SELECT on those columns, and the API has SELECT on
        # secret_id only. No RETURNING, for the same reason.
        stmt = pg_insert(SealedValue).values(secret_id=secret_id, **sealed)
        await self._session.execute(stmt.on_conflict_do_update(index_elements=[SealedValue.secret_id], set_=sealed))

    async def get(self, secret_id: UUID) -> SecretValue:
        if self._private_half is None:
            raise NoPrivateKey("this process holds no private half: only the executor opens values")
        row = (
            await self._session.execute(select(SealedValue).where(SealedValue.secret_id == secret_id))
        ).scalar_one_or_none()
        if row is None:
            raise SecretNotFound(str(secret_id))
        return SecretValue(crypto.open_sealed(self._private_half, secret_id, row.wrapped_key, row.ciphertext))

    async def delete(self, secret_id: UUID) -> None:
        # The value goes with its secret: secret_values.secret_id is ON DELETE CASCADE.
        return None
