"""One execution, from the request to the answer (PRD §10.3). The only unit that holds values.

The checks come first and open nothing. Then the use is recorded and committed: the secret_usage rows with
execution.started. Only then are the values opened, so a value is never opened without a record.

No message, repr, exception, event or log line holds a value or anything computed from one: secrets are named."""

import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import AuditChainBusy, Event, record
from app.core.config import Settings
from app.executor import audit
from app.executor.output import margin_for
from app.executor.schemas import ExecutionRequest
from app.executor.script import NotExportable, quote
from app.inventory.models import Server
from app.vault.backend import DatabaseSecretBackend
from app.vault.crypto import MasterKey, VaultError
from app.vault.models import Secret, SecretGrant, SecretUsage
from app.vault.redactor import Redactor, ValueTooShort
from app.vault.value import SecretValue

logger = logging.getLogger("app.executor")


class ExecutionFailed(Exception):
    """The execution ended before its command ran: the status to answer and the reason, never a value."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(eq=False, repr=False)
class Prepared:
    """An execution checked, recorded and with its values open. It holds values: never printed."""

    execution_id: UUID
    server: Server
    names: tuple[str, ...]  # stored spellings, request order
    exports: list[tuple[str, bytes]]  # (env_var, value)
    redactor: Redactor | None
    margin: int
    cap: int
    timeout: int


class Executor:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], private_half: MasterKey, settings: Settings) -> None:
        self._sessions = sessions
        self._private_half = private_half
        self._settings = settings

    async def _record_alone(self, event: Event) -> None:
        async with self._sessions() as session:
            # record() last: it holds the audit chain lock until the commit.
            await record(session, event)
            await session.commit()

    async def _refuse(
        self, execution_id: UUID, server_id: UUID, server: Server | None, status: int, reason: str, request
    ) -> ExecutionFailed:
        await self._record_alone(audit.refused(execution_id, server_id, server, reason, request))
        logger.info(
            "execution %s refused on %s: %s (secrets %s)",
            execution_id,
            server.name if server else server_id,
            reason,
            ", ".join(request.secrets) or "none",
        )
        return ExecutionFailed(status, reason)

    async def _end(self, execution_id: UUID, server: Server, reason: str) -> ExecutionFailed:
        """execution.finished with the result error, after the use was recorded. A failed write is logged: the
        caller still gets the reason."""
        try:
            await self._record_alone(audit.finished_error(execution_id, server, reason))
        except (AuditChainBusy, SQLAlchemyError, OSError):
            logger.exception("execution %s: execution.finished could not be written", execution_id)
        logger.info("execution %s on %s ended: %s", execution_id, server.name, reason)
        return ExecutionFailed(409, reason)

    def _bounds(self, request: ExecutionRequest) -> tuple[int, int]:
        settings = self._settings
        timeout = request.timeout_seconds or settings.executor_timeout_seconds
        if timeout > settings.executor_max_timeout_seconds:
            raise ExecutionFailed(422, "timeout_too_long")
        cap = request.max_output_bytes or settings.executor_max_output_bytes()
        if cap > settings.executor_max_output_bytes():
            raise ExecutionFailed(422, "output_cap_too_large")
        return timeout, cap

    async def prepare(self, request: ExecutionRequest) -> Prepared:
        """Checks the request, records the use, then opens the values. ExecutionFailed with the status and reason
        when it stops."""
        timeout, cap = self._bounds(request)
        execution_id = uuid4()

        async with self._sessions() as session:
            server = await session.scalar(select(Server).where(Server.id == request.server_id))
            if server is None:
                raise await self._refuse(execution_id, request.server_id, None, 404, "server_not_found", request)
            reason = None
            if server.os != "linux":
                reason = "not_an_ssh_server"
            elif server.host_key is None:
                reason = "host_key_not_pinned"
            elif server.host_key_changed_at is not None:
                reason = "host_key_changed"
            secrets: list[Secret] = []
            if reason is None and request.secrets:
                reason, secrets = await self._secrets(session, server, request.secrets)
        if reason is not None:
            raise await self._refuse(execution_id, server.id, server, 409, reason, request)
        names = tuple(secret.name for secret in secrets)

        try:
            async with self._sessions() as session:
                if secrets:
                    await session.execute(
                        insert(SecretUsage).values(
                            [
                                {
                                    "secret_id": secret.id,
                                    "server_id": server.id,
                                    "server_name": server.name,
                                    "tool": request.tool,
                                }
                                for secret in secrets
                            ]
                        )
                    )
                # record() last: it holds the audit chain lock until the commit.
                await record(session, audit.started(execution_id, server, request, names, timeout, cap))
                await session.commit()
        except (AuditChainBusy, SQLAlchemyError, OSError):
            logger.exception("execution %s on %s: the use could not be recorded", execution_id, server.name)
            raise ExecutionFailed(503, "audit_unavailable") from None

        values: dict[str, SecretValue] = {}
        try:
            async with self._sessions() as session:
                backend = DatabaseSecretBackend(session, self._private_half)
                for secret in secrets:
                    values[secret.name] = await backend.get(secret.id)
        except VaultError:
            raise await self._end(execution_id, server, "value_unreadable") from None
        try:
            for value in values.values():
                quote(value.reveal())
        except NotExportable:
            raise await self._end(execution_id, server, "value_not_exportable") from None
        try:
            redactor = Redactor(values) if values else None
        except ValueTooShort:
            raise await self._end(execution_id, server, "value_too_short") from None

        exports = [(secret.env_var, values[secret.name].reveal()) for secret in secrets]
        margin = margin_for(max((len(value) for _, value in exports), default=0))
        return Prepared(execution_id, server, names, exports, redactor, margin, cap, timeout)

    async def _secrets(
        self, session: AsyncSession, server: Server, asked: list[str]
    ) -> tuple[str | None, list[Secret]]:
        """The secrets asked for, in request order, or the reason one of them may not be used here."""
        rows = await session.scalars(select(Secret).where(func.lower(Secret.name).in_([n.lower() for n in asked])))
        by_key = {secret.name.lower(): secret for secret in rows}
        if any(name.lower() not in by_key for name in asked):
            return "unknown_secret", []
        secrets = [by_key[name.lower()] for name in asked]
        if any(secret.env_var is None for secret in secrets):
            return "secret_not_exportable", []
        if len({secret.env_var for secret in secrets}) != len(secrets):
            return "duplicate_env_var", []
        allowed = set(
            await session.scalars(
                select(SecretGrant.secret_id).where(
                    SecretGrant.server_id == server.id, SecretGrant.secret_id.in_([s.id for s in secrets])
                )
            )
        )
        if any(secret.id not in allowed for secret in secrets):
            return "secret_not_allowed", []
        return None, secrets
