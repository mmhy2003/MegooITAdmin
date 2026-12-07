"""The vault door's openings: the fixed list of what each caller may ask for, and the steps of one opening. The
executor reads the sealed blob itself, as its own role and by ID, records the opening in vault_openings and commits,
and only then opens the blob. Nothing here logs or raises with a value."""

import logging
from uuid import UUID

from fastapi import Request
from sqlalchemy import insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import record, source_of
from app.executor import audit
from app.vault import crypto
from app.vault.crypto import MasterKey, ValueUndecryptable
from app.vault.models import PlatformSshKey, VaultOpening

logger = logging.getLogger("app.executor.vault")

KINDS = frozenset({"ssh-key", "desktop-password", "channel-secret", "email-password", "recording-key"})
ALLOWED: dict[str, frozenset[str]] = {
    "backend": frozenset(KINDS | {"totp-check"}),
    "collector": frozenset({"ssh-key"}),
    "logs": frozenset({"ssh-key"}),
}


class OpeningFailed(Exception):
    """An opening that answers no value: its HTTP status and the detail the caller reads."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


async def record_opening(session: AsyncSession, caller: str, kind: str, target_id: UUID | None) -> None:
    """Writes one vault_openings row and commits it. A Core insert: the executor's role may not select the row back."""
    await session.execute(insert(VaultOpening).values(kind=kind, target_id=target_id, caller=caller))
    await session.commit()


async def _read_blob(session: AsyncSession, kind: str, target_id: UUID | None) -> tuple[str, bytes | None] | None:
    """The row the blob is bound to and the blob, read with only the columns the executor's role may select. None
    when there is no row."""
    if kind == "ssh-key":
        row = (await session.execute(select(PlatformSshKey.id, PlatformSshKey.sealed))).first()
        return None if row is None else (str(row.id), row.sealed)
    raise ValueError(f"no opening of the kind {kind}")


class Openings:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], master_key: MasterKey) -> None:
        self._sessions = sessions
        self._master_key = master_key

    async def require(self, request: Request, caller: str, kind: str) -> None:
        """403 not_allowed, with a vault.access_denied event, for an opening this caller may not ask for."""
        if kind in ALLOWED[caller]:
            return
        logger.info("vault door: %s %s %s", caller, kind, "not_allowed")
        async with self._sessions() as session:
            # record() last: it holds the audit chain lock until the commit.
            await record(session, audit.vault_access_denied(source_of(request), caller, kind))
            await session.commit()
        raise OpeningFailed(403, "not_allowed")

    async def open(self, caller: str, kind: str, target_id: UUID | None) -> bytes:
        """The opened value. The opening is committed before the blob is opened: if it cannot be, nothing is."""
        try:
            async with self._sessions() as session:
                found = await _read_blob(session, kind, target_id)
                if found is None or found[1] is None:
                    raise self._failed(caller, kind, 404, "not_found")
                bound_to, blob = found
                if not crypto.is_sealed_blob(blob):
                    raise self._failed(caller, kind, 409, "not_resealed")
                await record_opening(session, caller, kind, target_id)
        except (SQLAlchemyError, OSError):
            logger.exception("vault door: %s %s %s", caller, kind, "database_unavailable")
            raise OpeningFailed(503, "database_unavailable") from None
        try:
            value = crypto.open_blob(self._master_key, kind, bound_to, blob)
        except ValueUndecryptable:
            raise self._failed(caller, kind, 409, "undecryptable") from None
        logger.info("vault door: %s %s %s", caller, kind, "opened")
        return value

    @staticmethod
    def _failed(caller: str, kind: str, status: int, detail: str) -> OpeningFailed:
        logger.info("vault door: %s %s %s", caller, kind, detail)
        return OpeningFailed(status, detail)
