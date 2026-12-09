"""The gateway's decision model, built from the Owner's settings (the decision_model row) at each classification.

The gateway's role reads every column of the row but the key; the key comes from the vault door, opened again only
when the row's updated_at moved. A vault door that does not answer makes the model silent with vault_unavailable, and
the next classification asks the door again.
"""

import logging
from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.decision import client
from app.decision.models import DecisionModelSettings
from app.gateway.classifier.classify import MODEL_TIMEOUT_SECONDS
from app.gateway.classifier.model import Answer, DecisionModel, Silent
from app.vault.crypto import VaultError
from app.vault.door import OpeningNotFound, VaultDoor, door
from app.vault.value import SecretValue

logger = logging.getLogger("app.gateway.decision")


class LiteLlmModel:
    """The Owner's decision model, asked through LiteLLM."""

    def __init__(
        self, name: str, api_base: str | None, key: SecretValue | None, timeout: float = MODEL_TIMEOUT_SECONDS
    ) -> None:
        self.name = name
        self.api_base = api_base
        self.key = key
        self.timeout = timeout

    async def classify(self, command: str) -> Answer:
        key = None if self.key is None else self.key.reveal().decode()
        return await client.ask(self.name, self.api_base, key, command, self.timeout)


class SilentModel:
    """A model that is always silent with one reason: the gateway could not get the key."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def classify(self, command: str) -> Answer:
        raise Silent(self.reason)


class DecisionModels:
    """The decision model as the settings say now, with the key kept while the row is unchanged."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], vault: Callable[[], VaultDoor] = door) -> None:
        self._sessions = sessions
        self._vault = vault
        self._updated_at: datetime | None = None
        self._key: SecretValue | None = None

    async def model_now(self, timeout: float = MODEL_TIMEOUT_SECONDS) -> DecisionModel | None:
        """None while the model is off or not set up. The key is opened again only when updated_at moved."""
        s = DecisionModelSettings
        async with self._sessions() as session:
            row = (await session.execute(select(s.id, s.enabled, s.model, s.api_base, s.updated_at))).one()
        if not row.enabled or row.model is None:
            return None
        if row.updated_at != self._updated_at:
            try:
                key: SecretValue | None = await self._vault().model_key()
            except OpeningNotFound:
                key = None
            except VaultError:
                logger.warning("decision model silent reason=vault_unavailable")
                return SilentModel("vault_unavailable")
            self._key, self._updated_at = key, row.updated_at
        return LiteLlmModel(row.model, row.api_base, self._key, timeout)
