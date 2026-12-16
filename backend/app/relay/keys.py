"""The provider keys the relay holds in memory: one per profile, opened at the vault door again once it is older than
the ttl or the profile's key has changed since. A failed opening is not held, so the next request asks again."""

import time
from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from app.vault import door as vault_door
from app.vault.value import SecretValue


class KeyCache:
    def __init__(
        self,
        door: Callable[[], vault_door.VaultDoor] = vault_door.door,
        ttl: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._door = door
        self._ttl = ttl
        self._clock = clock
        self._entries: dict[UUID, tuple[datetime, float, SecretValue]] = {}

    async def get(self, profile_id: UUID, key_changed_at: datetime) -> SecretValue:
        """The profile's key. VaultUnavailable and OpeningNotFound pass through."""
        entry = self._entries.get(profile_id)
        now = self._clock()
        if entry is not None and entry[0] == key_changed_at and now - entry[1] <= self._ttl:
            return entry[2]
        key = await self._door().agent_key(profile_id)
        self._entries[profile_id] = (key_changed_at, now, key)
        return key
