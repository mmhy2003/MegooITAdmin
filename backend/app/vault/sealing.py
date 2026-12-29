"""Sealing a vault-held value through the caller's own session: the active master key's public half is enough, so the
backend, the collector and the logs worker seal without ever being able to open."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.vault import crypto, keys

EMAIL_ROW = "notification_email"  # bound_to of the email password, which has no row ID of its own
DECISION_MODEL_ROW = "decision_model"  # bound_to of the model key, which has no row ID of its own either
EMBEDDING_MODEL_ROW = "embedding_model"  # bound_to of the embedding key, the same


async def seal_value(session: AsyncSession, purpose: str, bound_to: UUID | str, value: bytes) -> bytes:
    """Seals with the active vault_keys row. No active row raises keys.NoMasterKey. Never commits."""
    active = await keys.active_key(session)
    if active is None:
        raise keys.NoMasterKey("no master key is registered: run python -m app.vault.cli init-key on the executor")
    return crypto.seal_blob(crypto.load_public_half(active.public_key), active.id, purpose, str(bound_to), value)
