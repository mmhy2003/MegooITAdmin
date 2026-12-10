"""One execution, from the request to the answer (PRD §10.3). The only unit that holds values.

The checks come first and open nothing. Then the execution is recorded and committed: its executions row on its
basis (an approval or an allowlist entry; the database's trigger lets it in or refuses it), the secret_usage rows
linked to it, and execution.started. Only then are the values opened, so a value is never opened without a record.
Then the script, the export lines and the command, goes to a shell's stdin on the server, and the output is redacted,
then cut. A file write is parsed before anything is recorded, and done by app.executor.files instead of a script.
The result is written on the row with execution.finished; a row left unfinished when the executor stopped is closed
as interrupted at its next start.

No message, repr, exception, event or log line holds a value or anything computed from one: secrets are named."""

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.approvals.models import Execution
from app.audit import AuditChainBusy, Event, record
from app.core.config import Settings
from app.executor import audit, files
from app.executor.audit import Asked
from app.executor.basis import refusal_of, who_asked
from app.executor.files import BadFileWrite, FileWrite
from app.executor.output import margin_for, redact_and_cut
from app.executor.schemas import ExecutionRequest, ExecutionResult
from app.executor.script import NotExportable, build_script, quote
from app.inventory.connection import ConnectionRefused, open_connection
from app.inventory.models import Server
from app.ssh import client
from app.ssh import keys as ssh_keys
from app.vault.backend import DatabaseSecretBackend
from app.vault.crypto import MasterKey, VaultError
from app.vault.models import Secret, SecretUsage
from app.vault.redactor import Redactor, ValueTooShort
from app.vault.usable import usable_secrets
from app.vault.value import SecretValue

logger = logging.getLogger("app.executor")

INTERRUPTED = "interrupted"

# The reasons of a failure to reach the server or of a broken connection; any other SshFailure is ssh_error.
_SSH_REASONS: dict[type[client.SshFailure], str] = {
    client.HostKeyChanged: "host_key_changed",
    client.Unreachable: "unreachable",
    client.KeyRefused: "key_refused",
}


def _ssh_reason(failure: client.SshFailure) -> str:
    return _SSH_REASONS.get(type(failure), "ssh_error")


def _account_of(server: Server) -> str:
    """The account the server's commands run as: its command account, else its login account."""
    return server.connection_settings.get("command_account") or server.connection_settings["username"]


class ExecutionFailed(Exception):
    """The execution ended before its command ran, or its connection broke: the status to answer and the reason, and
    for a refused basis why, never a value."""

    def __init__(self, status: int, reason: str, why: str | None = None) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.why = why


@dataclass(eq=False, repr=False)
class Prepared:
    """An execution checked, recorded and with its values open. It holds values: never printed."""

    execution_id: UUID
    server: Server
    asked: Asked
    names: tuple[str, ...]  # stored spellings, request order
    exports: list[tuple[str, bytes]]  # (env_var, value)
    redactor: Redactor | None
    margin: int
    cap: int
    timeout: int
    file_write: FileWrite | None = None  # the parsed text of a file_write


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
        self,
        execution_id: UUID,
        server_id: UUID,
        server: Server | None,
        asked: Asked,
        status: int,
        reason: str,
        why: str | None = None,
    ) -> ExecutionFailed:
        await self._record_alone(audit.refused(execution_id, server_id, server, asked, reason, why))
        logger.info(
            "execution %s refused on %s: %s%s (secrets %s)",
            execution_id,
            server.name if server else server_id,
            reason,
            f" ({why})" if why else "",
            ", ".join(asked.request.secrets) or "none",
        )
        return ExecutionFailed(status, reason, why)

    async def _finish(self, execution_id: UUID, event: Event, **result: object) -> None:
        """The result on the row and execution.finished, in one transaction of their own. A failed write is logged:
        the caller still gets the answer."""
        try:
            async with self._sessions() as session:
                await session.execute(
                    update(Execution)
                    .where(Execution.id == execution_id)
                    .values(finished_at=func.now(), **result)
                    .execution_options(synchronize_session=False)
                )
                # record() last: it holds the audit chain lock until the commit.
                await record(session, event)
                await session.commit()
        except (AuditChainBusy, SQLAlchemyError, OSError):
            logger.exception("execution %s: execution.finished could not be written", execution_id)

    async def _end(
        self, execution_id: UUID, server: Server, asked: Asked, reason: str, status: int = 409
    ) -> ExecutionFailed:
        """The result error and execution.finished, after the use was recorded."""
        await self._finish(execution_id, audit.finished_error(execution_id, server, asked, reason), error=reason)
        logger.info("execution %s on %s ended: %s", execution_id, server.name, reason)
        return ExecutionFailed(status, reason)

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
        """Checks the request, records the execution on its basis with the use, then opens the values. ExecutionFailed
        with the status and reason when it stops."""
        timeout, cap = self._bounds(request)
        file_write = None
        if request.kind == "file_write":
            try:
                file_write = files.parse(request.command)
            except BadFileWrite:
                raise ExecutionFailed(422, "bad_file_write") from None
        execution_id = uuid4()

        async with self._sessions() as session:
            asked = Asked(request, *await who_asked(session, request.tool_call_id))
            server = await session.scalar(select(Server).where(Server.id == request.server_id))
            if server is None:
                raise await self._refuse(execution_id, request.server_id, None, asked, 404, "server_not_found")
            reason = None
            if server.os != "linux":
                reason = "not_an_ssh_server"
            elif server.host_key is None:
                reason = "host_key_not_pinned"
            elif server.host_key_changed_at is not None:
                reason = "host_key_changed"
            secrets: list[Secret] = []
            if reason is None and request.secrets:
                reason, secrets = await usable_secrets(session, server.id, request.secrets)
        if reason is not None:
            raise await self._refuse(execution_id, server.id, server, asked, 409, reason)
        names = tuple(secret.name for secret in secrets)

        try:
            async with self._sessions() as session:
                # The trigger decides here: a row its basis does not allow is refused, and nothing else is written.
                await session.execute(
                    insert(Execution).values(
                        id=execution_id,
                        approval_id=request.approval_id,
                        allowlist_id=request.allowlist_id,
                        tool_call_id=request.tool_call_id,
                        kind=request.kind,
                        server_id=server.id,
                        server_name=server.name,
                        command=request.command,
                        secret_names=list(names),
                    )
                )
                if secrets:
                    await session.execute(
                        insert(SecretUsage).values(
                            [
                                {
                                    "secret_id": secret.id,
                                    "server_id": server.id,
                                    "server_name": server.name,
                                    "tool": request.tool,
                                    "execution_id": execution_id,
                                }
                                for secret in secrets
                            ]
                        )
                    )
                # record() last: it holds the audit chain lock until the commit.
                event = audit.started(execution_id, server, asked, names, timeout, cap, _account_of(server))
                await record(session, event)
                await session.commit()
        except IntegrityError as error:
            # Closing the session rolled the transaction back: the refusal is recorded alone.
            reason, why = refusal_of(error)
            raise await self._refuse(execution_id, server.id, server, asked, 409, reason, why) from None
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
            raise await self._end(execution_id, server, asked, "value_unreadable") from None
        try:
            for value in values.values():
                quote(value.reveal())
        except NotExportable:
            raise await self._end(execution_id, server, asked, "value_not_exportable") from None
        try:
            redactor = Redactor(values) if values else None
        except ValueTooShort:
            raise await self._end(execution_id, server, asked, "value_too_short") from None

        exports = [(secret.env_var, values[secret.name].reveal()) for secret in secrets]
        margin = margin_for(max((len(value) for _, value in exports), default=0))
        return Prepared(execution_id, server, asked, names, exports, redactor, margin, cap, timeout, file_write)

    async def execute(self, request: ExecutionRequest) -> ExecutionResult:
        """Prepares the execution, then runs its script on the server and answers the redacted output, cut to the
        cap. ExecutionFailed with the status and reason when it stops before the command ran or the connection
        broke. The values and the redactor are dropped when it returns."""
        prepared = await self.prepare(request)
        try:
            return await self._run(request, prepared)
        finally:
            prepared.exports.clear()
            prepared.redactor = None
            del prepared

    async def _run(self, request: ExecutionRequest, prepared: Prepared) -> ExecutionResult:
        execution_id, server, asked = prepared.execution_id, prepared.server, prepared.asked
        started = time.monotonic()
        # A command account signs in with the commands key only; the login account with the platform's key.
        command_account = server.connection_settings.get("command_account")
        try:
            key = ssh_keys.commands_key() if command_account else None
            async with open_connection(
                server, actor=audit.EXECUTOR, source=None, username=command_account, key=key
            ) as conn:
                info = await client.shell_of(conn)
                # Without timeout nothing runs: the server could not end the command.
                result = None
                written = None
                if info.has_timeout and prepared.file_write is not None:
                    written = await files.write(
                        conn, prepared.file_write, prepared.cap, shell=info.shell, timeout=prepared.timeout
                    )
                elif info.has_timeout:
                    result = await client.run_stdin_script(
                        conn,
                        info.shell,
                        build_script(prepared.exports, request.command),
                        timeout=prepared.timeout,
                        keep=prepared.cap + prepared.margin,
                    )
        except ConnectionRefused as refused:
            raise await self._end(execution_id, server, asked, refused.detail) from None
        except client.SshFailure as failure:
            raise await self._end(execution_id, server, asked, _ssh_reason(failure), 502) from None
        except asyncio.CancelledError:
            # The caller went away: the started execution still gets its end, then the cancellation goes on.
            await self._end(execution_id, server, asked, "cancelled")
            raise
        except Exception:
            await self._end(execution_id, server, asked, "internal_error")
            raise
        duration_ms = int((time.monotonic() - started) * 1000)
        if written is not None:
            return await self._written(request, prepared, written, info.shell, duration_ms)
        if result is None:
            raise await self._end(execution_id, server, asked, "timeout_unavailable")

        cut = redact_and_cut(result.kept, result.output_bytes, prepared.cap, prepared.margin, prepared.redactor)
        timed_out = result.clock_ran_out or (
            result.exit_status in (124, 137) and duration_ms >= prepared.timeout * 1000
        )
        event = audit.finished(
            execution_id,
            server,
            asked,
            exit_status=result.exit_status,
            timed_out=timed_out,
            shell=info.shell,
            duration_ms=duration_ms,
            output_bytes=result.output_bytes,
            truncated=cut.truncated,
            output_sha256=cut.sha256,
        )
        # The stored output and the answer are the same text; PostgreSQL's text holds no NUL.
        output = cut.output.decode("utf-8", "replace").replace("\x00", "\ufffd")
        await self._finish(
            execution_id,
            event,
            exit_status=result.exit_status,
            timed_out=timed_out,
            output=output,
            output_bytes=result.output_bytes,
            truncated=cut.truncated,
            duration_ms=duration_ms,
            shell=info.shell,
        )
        outcome = "timed out" if timed_out else f"exit {result.exit_status}"
        logger.info(
            "execution %s on %s ran: %s (secrets %s)",
            execution_id,
            server.name,
            outcome,
            ", ".join(prepared.names) or "none",
        )
        return ExecutionResult(
            execution_id=execution_id,
            kind=request.kind,
            exit_status=result.exit_status,
            output=output,
            output_bytes=result.output_bytes,
            truncated=cut.truncated,
            timed_out=timed_out,
            shell=info.shell,
            duration_ms=duration_ms,
        )

    async def _written(
        self,
        request: ExecutionRequest,
        prepared: Prepared,
        written: files.FileWriteResult,
        shell: client.ShellName,
        duration_ms: int,
    ) -> ExecutionResult:
        """A file write's result on the row with execution.finished: exit status 0 and the diff, or its error."""
        execution_id, server, asked = prepared.execution_id, prepared.server, prepared.asked
        exit_status = None if written.error else 0
        if written.error:
            event = audit.finished_error(execution_id, server, asked, written.error)
        else:
            event = audit.finished(
                execution_id,
                server,
                asked,
                exit_status=exit_status,
                timed_out=False,
                shell=shell,
                duration_ms=duration_ms,
                output_bytes=written.output_bytes,
                truncated=written.truncated,
                output_sha256=hashlib.sha256(written.output.encode()).hexdigest(),
            )
        await self._finish(
            execution_id,
            event,
            exit_status=exit_status,
            timed_out=False,
            error=written.error,
            output=written.output,
            output_bytes=written.output_bytes,
            truncated=written.truncated,
            duration_ms=duration_ms,
            shell=shell,
        )
        logger.info("execution %s on %s wrote a file: %s", execution_id, server.name, written.error or "done")
        return ExecutionResult(
            execution_id=execution_id,
            kind=request.kind,
            error=written.error,
            exit_status=exit_status,
            output=written.output,
            output_bytes=written.output_bytes,
            truncated=written.truncated,
            timed_out=False,
            shell=shell,
            duration_ms=duration_ms,
        )


async def close_unfinished(sessions: async_sessionmaker[AsyncSession]) -> int:
    """Closes every execution left without a result, because the executor stopped while it ran: its error is
    interrupted, and each gets its execution.finished, in one transaction. Returns how many were closed."""
    async with sessions() as session:
        rows = (
            await session.execute(
                update(Execution)
                .where(Execution.finished_at.is_(None))
                .values(finished_at=func.now(), error=INTERRUPTED)
                .returning(
                    Execution.id,
                    Execution.approval_id,
                    Execution.allowlist_id,
                    Execution.tool_call_id,
                    Execution.kind,
                    Execution.server_id,
                    Execution.server_name,
                )
                .execution_options(synchronize_session=False)
            )
        ).all()
        events = []
        for row in rows:
            person, agent_session_id = await who_asked(session, row.tool_call_id)
            server = None
            if row.server_id is not None:
                server = await session.scalar(select(Server).where(Server.id == row.server_id))
            if row.approval_id is not None:
                basis = {"approval_id": str(row.approval_id)}
            else:
                basis = {"allowlist_id": str(row.allowlist_id)}
            events.append(
                audit.interrupted(
                    row.id,
                    row.server_id,
                    row.server_name,
                    server,
                    row.tool_call_id,
                    row.kind,
                    basis,
                    person,
                    agent_session_id,
                )
            )
        # record() last: it holds the audit chain lock until the commit.
        for event in events:
            await record(session, event)
        await session.commit()
    return len(rows)
