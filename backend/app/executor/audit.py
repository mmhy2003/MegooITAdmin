"""The executor's audit events. Each names its server as the target and carries the execution's ID, and the server's
group when it is known, in the context. No event holds a value or the output: only secret names, and the output's size,
whether it was cut and its SHA-256."""

from uuid import UUID

from app.audit import Actor, Event, Result, Source, Target
from app.executor.schemas import ExecutionRequest
from app.inventory.models import Server

EXECUTOR = Actor.system("executor")
EXECUTION_STARTED = "execution.started"
EXECUTION_FINISHED = "execution.finished"
EXECUTION_REFUSED = "execution.refused"
ACCESS_DENIED = "executor.access_denied"
VAULT_ACCESS_DENIED = "vault.access_denied"
SSH_KEY_CREATED = "platform.ssh_key.created"
SSH_KEY_TAKEN_OVER = "platform.ssh_key.taken_over"


def server_target(server_id: UUID, name: str | None) -> Target:
    return Target(type="server", id=str(server_id), name=name)


def context(execution_id: UUID, server: Server | None) -> dict[str, str]:
    found = {"execution_id": str(execution_id)}
    if server is not None:
        found["server_group_id"] = str(server.server_group_id)
    return found


def _event(action: str, execution_id: UUID, server_id: UUID, server: Server | None, result: Result, detail) -> Event:
    return Event(
        action=action,
        actor=EXECUTOR,
        result=result,
        target=server_target(server_id, server.name if server else None),
        context=context(execution_id, server),
        result_detail=detail,
    )


def started(
    execution_id: UUID, server: Server, request: ExecutionRequest, names: tuple[str, ...], timeout: int, cap: int
) -> Event:
    """The use is recorded, before any value is opened. `names` are the stored spellings."""
    detail = {
        "command": request.command,
        "secrets": list(names),
        "tool": request.tool,
        "timeout_seconds": timeout,
        "max_output_bytes": cap,
    }
    return _event(EXECUTION_STARTED, execution_id, server.id, server, Result.SUCCESS, detail)


def refused(
    execution_id: UUID, server_id: UUID, server: Server | None, reason: str, request: ExecutionRequest
) -> Event:
    """A check failed: nothing was opened and nothing ran. The secrets as the caller named them."""
    detail = {"reason": reason, "secrets": list(request.secrets), "tool": request.tool}
    return _event(EXECUTION_REFUSED, execution_id, server_id, server, Result.FAILURE, detail)


def finished(
    execution_id: UUID,
    server: Server,
    *,
    exit_status: int | None,
    timed_out: bool,
    shell: str,
    duration_ms: int,
    output_bytes: int,
    truncated: bool,
    output_sha256: str,
) -> Event:
    """The command ran: success for exit 0 within the time, else failure."""
    detail = {
        "exit_status": exit_status,
        "timed_out": timed_out,
        "shell": shell,
        "duration_ms": duration_ms,
        "output_bytes": output_bytes,
        "truncated": truncated,
        "output_sha256": output_sha256,
    }
    result = Result.SUCCESS if exit_status == 0 and not timed_out else Result.FAILURE
    return _event(EXECUTION_FINISHED, execution_id, server.id, server, result, detail)


def finished_error(execution_id: UUID, server: Server, reason: str) -> Event:
    """The execution ended after its use was recorded, without the command having run, or with the connection broken."""
    return _event(EXECUTION_FINISHED, execution_id, server.id, server, Result.ERROR, {"reason": reason})


def access_denied(source: Source) -> Event:
    """A caller at the door with a wrong or missing token."""
    return Event(action=ACCESS_DENIED, actor=EXECUTOR, result=Result.FAILURE, source=source)


def vault_access_denied(source: Source, caller: str | None = None, kind: str | None = None) -> Event:
    """A caller at the vault door with a wrong or missing token, or asking for an opening it may not ask for. The
    caller and the kind only when the token was right; never what was sent."""
    known = {"caller": caller, "kind": kind}
    detail = {name: value for name, value in known.items() if value is not None} or None
    return Event(action=VAULT_ACCESS_DENIED, actor=EXECUTOR, result=Result.FAILURE, source=source, result_detail=detail)


def _ssh_key_event(action: str, row_id: UUID, fp: str) -> Event:
    return Event(
        action=action,
        actor=EXECUTOR,
        result=Result.SUCCESS,
        target=Target(type="platform_ssh_key", id=str(row_id)),
        result_detail={"fingerprint": fp},
    )


def ssh_key_created(row_id: UUID, fp: str) -> Event:
    """A fresh install's platform SSH key was made and stored. The fingerprint only, never the key."""
    return _ssh_key_event(SSH_KEY_CREATED, row_id, fp)


def ssh_key_taken_over(row_id: UUID, fp: str) -> Event:
    """The old key file was stored, its stored copy proven, and the file deleted. The fingerprint only."""
    return _ssh_key_event(SSH_KEY_TAKEN_OVER, row_id, fp)
