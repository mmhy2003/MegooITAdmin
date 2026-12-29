"""The gateway's embedding model, built from the Owner's settings (the embedding_model row) at each use.

The gateway's role reads every column of the row but the key; the key comes from the vault door, opened again only
when the row's updated_at moved. A vault door that does not give the key is a failure of the model, with
vault_unavailable, and the next use asks the door again.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.embedding import client
from app.embedding.client import EmbeddingFailed
from app.embedding.models import EmbeddingModelSettings
from app.vault.crypto import VaultError
from app.vault.door import OpeningNotFound, VaultDoor, door
from app.vault.value import SecretValue


@dataclass(frozen=True)
class Embedder:
    """The embedding model as the settings said when it was built, asked through LiteLLM."""

    name: str
    api_base: str | None
    key: SecretValue | None
    generation: int
    updated_at: datetime

    async def embed(self, texts: Sequence[str], timeout: float) -> list[list[float]]:
        """One list of numbers per text, in the texts' order, or EmbeddingFailed(reason)."""
        key = None if self.key is None else self.key.reveal().decode()
        return await client.embed(self.name, self.api_base, key, texts, timeout)


class EmbeddingModels:
    """The embedding model as the settings say now, with the key kept while the row is unchanged."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], vault: Callable[[], VaultDoor] = door) -> None:
        self._sessions = sessions
        self._vault = vault
        self._updated_at: datetime | None = None
        self._key: SecretValue | None = None

    async def model_now(self) -> Embedder | None:
        """None while the model is off or not set up. EmbeddingFailed("vault_unavailable") when the vault door does
        not give the key."""
        s = EmbeddingModelSettings
        async with self._sessions() as session:
            query = select(s.enabled, s.model, s.api_base, s.generation, s.updated_at).where(s.id == 1)
            row = (await session.execute(query)).one()
        if not row.enabled or row.model is None:
            return None
        if row.updated_at != self._updated_at:
            try:
                key: SecretValue | None = await self._vault().embedding_key()
            except OpeningNotFound:
                key = None
            except VaultError:
                raise EmbeddingFailed("vault_unavailable") from None
            self._key, self._updated_at = key, row.updated_at
        return Embedder(row.model, row.api_base, self._key, row.generation, row.updated_at)
