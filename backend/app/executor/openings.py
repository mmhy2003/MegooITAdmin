"""The vault door's openings: the fixed list of what each caller may ask for, and the steps of one opening. The
executor reads the sealed blob itself, as its own role and by ID, records the opening in vault_openings and commits,
and only then opens the blob. Nothing here logs or raises with a value."""

import logging
from uuid import UUID

from fastapi import Request
from sqlalchemy import Select, insert, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.models import AgentProfile
from app.audit import manifest, record, source_of
from app.auth import clock, totp
from app.auth.models import User
from app.decision.models import DecisionModelSettings
from app.desktop.models import DesktopAccount
from app.embedding.models import EmbeddingModelSettings
from app.executor import audit
from app.inventory.models import Server, ServerGroup
from app.notify.models import NotificationChannel, NotificationEmail
from app.remote.models import RemoteSession
from app.vault import crypto, export_key
from app.vault.backend import DatabaseSecretBackend
from app.vault.crypto import MasterKey, ValueUndecryptable, VaultError
from app.vault.models import PlatformSshKey, Secret, SecretGrant, VaultOpening
from app.vault.redactor import Redactor
from app.vault.sealing import DECISION_MODEL_ROW, EMAIL_ROW, EMBEDDING_MODEL_ROW

logger = logging.getLogger("app.executor.vault")

KINDS = frozenset(
    {
        "ssh-key",
        "desktop-password",
        "channel-secret",
        "email-password",
        "recording-key",
        "model-key",
        "embedding-key",
        "agent-key",
    }
)
# A redaction opens the values of every secret allowed on a server, not one blob: it is not one of KINDS.
REDACTION = "redaction"
# The same with the secrets of a server group and those allowed on its servers, or with every secret of the vault.
GROUP_REDACTION = "group-redaction"
VAULT_REDACTION = "vault-redaction"
# A signature opens the audit export signing key to sign a manifest; the key never leaves.
SIGNATURE = "audit-export-signature"
ALLOWED: dict[str, frozenset[str]] = {
    # totp-check and command-account-check open no value: they are checks only the backend may ask for.
    "backend": frozenset(
        KINDS | {"totp-check", "command-account-check", REDACTION, GROUP_REDACTION, VAULT_REDACTION, SIGNATURE}
    ),
    "collector": frozenset({"ssh-key"}),
    "logs": frozenset({"ssh-key"}),
    "gateway": frozenset({"model-key", "embedding-key", GROUP_REDACTION}),
    "agent": frozenset({"agent-key"}),
    "relay": frozenset({"agent-key"}),
    # The indexer opens no value: it only has the texts of search documents redacted.
    "indexer": frozenset({VAULT_REDACTION}),
}
# Where each kind's blob is kept, besides the single rows of the SSH key, the email password and the keys of the
# decision and embedding models. Each is read with select(Model.id, column) only: the executor's role has column grants.
COLUMNS = {
    "desktop-password": DesktopAccount.password,
    "channel-secret": NotificationChannel.secret,
    "recording-key": RemoteSession.recording_key,
    "agent-key": AgentProfile.api_key,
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
        # The platform's key only: the commands key never leaves the executor.
        query = select(PlatformSshKey.id, PlatformSshKey.sealed).where(PlatformSshKey.purpose == "platform")
        row = (await session.execute(query)).first()
        return None if row is None else (str(row.id), row.sealed)
    if kind == "email-password":
        blob = await session.scalar(select(NotificationEmail.password).where(NotificationEmail.id == 1))
        return EMAIL_ROW, blob
    if kind == "model-key":
        blob = await session.scalar(select(DecisionModelSettings.api_key).where(DecisionModelSettings.id == 1))
        return DECISION_MODEL_ROW, blob
    if kind == "embedding-key":
        blob = await session.scalar(select(EmbeddingModelSettings.api_key).where(EmbeddingModelSettings.id == 1))
        return EMBEDDING_MODEL_ROW, blob
    column = COLUMNS[kind]
    blob = await session.scalar(select(column).where(column.table.c.id == target_id))
    return str(target_id), blob


async def _read_totp_secret(session: AsyncSession, user_id: UUID, pending: bool) -> tuple[str, bytes | None]:
    column = User.totp_pending_secret if pending else User.totp_secret
    return str(user_id), await session.scalar(select(column).where(User.id == user_id))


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
                bound_to, blob = self._checked(caller, kind, await _read_blob(session, kind, target_id))
                await record_opening(session, caller, kind, target_id)
        except (SQLAlchemyError, OSError):
            logger.exception("vault door: %s %s %s", caller, kind, "database_unavailable")
            raise OpeningFailed(503, "database_unavailable") from None
        value = self._open_blob(caller, kind, kind, bound_to, blob)
        logger.info("vault door: %s %s %s", caller, kind, "opened")
        return value

    async def totp_check(self, user_id: UUID, code: str, pending: bool, last_step: int | None) -> int | None:
        """The step the code matched, or None, checked against the person's active or pending secret. No value
        leaves, so no opening is recorded: the backend records every code check."""
        caller, kind = "backend", "totp-check"
        try:
            async with self._sessions() as session:
                bound_to, blob = self._checked(caller, kind, await _read_totp_secret(session, user_id, pending))
        except (SQLAlchemyError, OSError):
            logger.exception("vault door: %s %s %s", caller, kind, "database_unavailable")
            raise OpeningFailed(503, "database_unavailable") from None
        secret = self._open_blob(caller, kind, "totp-secret", bound_to, blob)
        step = totp.verify(secret.decode(), code, last_step, clock.now())
        logger.info("vault door: %s %s %s", caller, kind, "checked")
        return step

    async def redact(self, caller: str, server_id: UUID, texts: list[str]) -> tuple[list[str], list[int]]:
        """Each text with every form of the secrets allowed on the server replaced by its marker, and the number of
        markers written in each."""
        query = (
            select(Secret.id, Secret.name)
            .join(SecretGrant, SecretGrant.secret_id == Secret.id)
            .where(SecretGrant.server_id == server_id)
            .order_by(Secret.name)
        )
        found = select(Server.id).where(Server.id == server_id)
        return await self._redact(caller, REDACTION, server_id, query, texts, found=found)

    async def redact_group(self, caller: str, group_id: UUID, texts: list[str]) -> tuple[list[str], list[int]]:
        """The same with the group's own secrets and every secret allowed on one of its servers."""
        on_its_servers = (
            select(SecretGrant.secret_id)
            .join(Server, Server.id == SecretGrant.server_id)
            .where(Server.server_group_id == group_id)
        )
        query = (
            select(Secret.id, Secret.name)
            .where(or_(Secret.server_group_id == group_id, Secret.id.in_(on_its_servers)))
            .order_by(Secret.name)
        )
        found = select(ServerGroup.id).where(ServerGroup.id == group_id)
        return await self._redact(caller, GROUP_REDACTION, group_id, query, texts, found=found)

    async def redact_vault(self, caller: str, texts: list[str]) -> tuple[list[str], list[int]]:
        """The same with every secret of the vault."""
        query = select(Secret.id, Secret.name).order_by(Secret.name)
        return await self._redact(caller, VAULT_REDACTION, None, query, texts)

    async def _redact(
        self,
        caller: str,
        kind: str,
        target_id: UUID | None,
        query: Select[tuple[UUID, str]],
        texts: list[str],
        *,
        found: Select[tuple[UUID]] | None = None,
    ) -> tuple[list[str], list[int]]:
        """Each text with every form of the query's secrets replaced by its marker, and the number of markers written
        in each: 404 not_found when the found query, if any, finds no row. The opening is committed before any value
        is opened; no secrets opens nothing and records nothing."""
        try:
            async with self._sessions() as session:
                if found is not None and await session.scalar(found) is None:
                    raise self._failed(caller, kind, 404, "not_found")
                secrets = list(await session.execute(query))
                if secrets:
                    await record_opening(session, caller, kind, target_id)
        except (SQLAlchemyError, OSError):
            logger.exception("vault door: %s %s %s", caller, kind, "database_unavailable")
            raise OpeningFailed(503, "database_unavailable") from None
        if not secrets:
            return list(texts), [0] * len(texts)
        try:
            async with self._sessions() as session:
                backend = DatabaseSecretBackend(session, self._master_key)
                redactor = Redactor({name: await backend.get(secret_id) for secret_id, name in secrets})
        except (SQLAlchemyError, OSError):
            logger.exception("vault door: %s %s %s", caller, kind, "database_unavailable")
            raise OpeningFailed(503, "database_unavailable") from None
        except VaultError:
            # ValueTooShort and SecretNotFound are VaultErrors too: neither says anything of a value.
            raise self._failed(caller, kind, 409, "undecryptable") from None
        redacted = [redactor.redact_counted(text) for text in texts]
        logger.info("vault door: %s %s %s", caller, kind, "redacted")
        return [text for text, _ in redacted], [markers for _, markers in redacted]

    async def sign_export(self, caller: str, data: bytes) -> tuple[UUID, bytes]:
        """The active signing key's ID and its signature of data, which must be a manifest of this format naming that
        key. The opening is committed before the key is opened: if it cannot be, nothing is signed."""
        try:
            parsed = manifest.parse(data)
        except manifest.NotAManifest:
            raise self._failed(caller, SIGNATURE, 422, "not_a_manifest") from None
        try:
            async with self._sessions() as session:
                row = await export_key.active(session)
                if row is None:
                    raise self._failed(caller, SIGNATURE, 404, "not_found")
                if row.id != parsed.key.id:
                    raise self._failed(caller, SIGNATURE, 409, "not_the_active_key")
                await record_opening(session, caller, SIGNATURE, row.id)
        except (SQLAlchemyError, OSError):
            logger.exception("vault door: %s %s %s", caller, SIGNATURE, "database_unavailable")
            raise OpeningFailed(503, "database_unavailable") from None
        try:
            signature = export_key.sign(row, self._master_key, data)
        except ValueUndecryptable:
            raise self._failed(caller, SIGNATURE, 409, "undecryptable") from None
        logger.info("vault door: %s %s %s", caller, SIGNATURE, "signed")
        return row.id, signature

    def _checked(self, caller: str, kind: str, found: tuple[str, bytes | None] | None) -> tuple[str, bytes]:
        """The row the blob is bound to and the blob: 404 not_found for no row or no value, 409 not_resealed for a
        blob of before the vault door."""
        if found is None or found[1] is None:
            raise self._failed(caller, kind, 404, "not_found")
        bound_to, blob = found
        if not crypto.is_sealed_blob(blob):
            raise self._failed(caller, kind, 409, "not_resealed")
        return bound_to, blob

    def _open_blob(self, caller: str, kind: str, purpose: str, bound_to: str, blob: bytes) -> bytes:
        try:
            return crypto.open_blob(self._master_key, purpose, bound_to, blob)
        except ValueUndecryptable:
            raise self._failed(caller, kind, 409, "undecryptable") from None

    @staticmethod
    def _failed(caller: str, kind: str, status: int, detail: str) -> OpeningFailed:
        logger.info("vault door: %s %s %s", caller, kind, detail)
        return OpeningFailed(status, detail)
