"""The executor's audit events. Each names its server as the target and carries the execution's ID, and the server's
group when it is known, in the context. An execution's events also name its basis and kind, carry its tool call and
agent session in the context, and the person who asked as on_behalf_of. No event holds a value or the output: only
secret names, and the output's size, whether it was cut and its SHA-256."""

from dataclasses import dataclass
from uuid import UUID

from app.audit import Actor, Event, Person, Result, Source, Target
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
EXPORT_KEY_CREATED = "audit.export_key_created"


@dataclass(frozen=True)
class Asked:
    """What an execution was asked on: the request (its basis, kind and tool call), and the agent session that made
    the tool call and its person, None when they are not found."""

    request: ExecutionRequest
    person: Person | None = None
    agent_session_id: UUID | None = None


def server_target(server_id: UUID, name: str | None) -> Target:
    return Target(type="server", id=str(server_id), name=name)


def context(execution_id: UUID, server: Server | None) -> dict[str, str]:
    found = {"execution_id": str(execution_id)}
    if server is not None:
        found["server_group_id"] = str(server.server_group_id)
    return found


def _event(
    action: str, execution_id: UUID, server_id: UUID, server: Server | None, asked: Asked, result: Result, detail
) -> Event:
    found = context(execution_id, server)
    found["tool_call_id"] = str(asked.request.tool_call_id)
    if asked.agent_session_id is not None:
        found["agent_session_id"] = str(asked.agent_session_id)
    return Event(
        action=action,
        actor=EXECUTOR,
        result=result,
        on_behalf_of=asked.person,
        target=server_target(server_id, server.name if server else None),
        context=found,
        result_detail={**detail, "basis": asked.request.basis, "kind": asked.request.kind},
    )


def started(
    execution_id: UUID, server: Server, asked: Asked, names: tuple[str, ...], timeout: int, cap: int, account: str
) -> Event:
    """The use is recorded, before any value is opened. `names` are the stored spellings; `account` is the account
    the command runs as."""
    request = asked.request
    detail = {
        "command": request.command,
        "secrets": list(names),
        "tool": request.tool,
        "timeout_seconds": timeout,
        "max_output_bytes": cap,
        "account": account,
    }
    return _event(EXECUTION_STARTED, execution_id, server.id, server, asked, Result.SUCCESS, detail)


def refused(
    execution_id: UUID, server_id: UUID, server: Server | None, asked: Asked, reason: str, why: str | None = None
) -> Event:
    """A check failed, or the database refused the execution's row (then `why` says which check of its basis):
    nothing was opened and nothing ran. The secrets as the caller named them."""
    request = asked.request
    detail = {"reason": reason, "secrets": list(request.secrets), "tool": request.tool}
    if why is not None:
        detail["why"] = why
    return _event(EXECUTION_REFUSED, execution_id, server_id, server, asked, Result.FAILURE, detail)


def finished(
    execution_id: UUID,
    server: Server,
    asked: Asked,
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
    return _event(EXECUTION_FINISHED, execution_id, server.id, server, asked, result, detail)


def finished_error(execution_id: UUID, server: Server, asked: Asked, reason: str) -> Event:
    """The execution ended after its use was recorded, without the command having run, or with the connection broken."""
    return _event(EXECUTION_FINISHED, execution_id, server.id, server, asked, Result.ERROR, {"reason": reason})


def interrupted(
    execution_id: UUID,
    server_id: UUID | None,
    server_name: str,
    server: Server | None,
    tool_call_id: UUID,
    kind: str,
    basis: dict[str, str],
    person: Person | None,
    agent_session_id: UUID | None,
) -> Event:
    """An execution left without a result when the executor stopped, closed at its next start. Told from its row:
    the request is gone, and the server may be too."""
    found = context(execution_id, server)
    found["tool_call_id"] = str(tool_call_id)
    if agent_session_id is not None:
        found["agent_session_id"] = str(agent_session_id)
    return Event(
        action=EXECUTION_FINISHED,
        actor=EXECUTOR,
        result=Result.ERROR,
        on_behalf_of=person,
        target=Target(type="server", id=str(server_id) if server_id else None, name=server_name),
        context=found,
        result_detail={"reason": "interrupted", "basis": basis, "kind": kind},
    )


def access_denied(source: Source) -> Event:
    """A caller at the door with a wrong or missing token."""
    return Event(action=ACCESS_DENIED, actor=EXECUTOR, result=Result.FAILURE, source=source)


def vault_access_denied(source: Source, caller: str | None = None, kind: str | None = None) -> Event:
    """A caller at the vault door with a wrong or missing token, or asking for an opening it may not ask for. The
    caller and the kind only when the token was right; never what was sent."""
    known = {"caller": caller, "kind": kind}
    detail = {name: value for name, value in known.items() if value is not None} or None
    return Event(action=VAULT_ACCESS_DENIED, actor=EXECUTOR, result=Result.FAILURE, source=source, result_detail=detail)


def _ssh_key_event(action: str, row_id: UUID, detail: dict[str, str]) -> Event:
    return Event(
        action=action,
        actor=EXECUTOR,
        result=Result.SUCCESS,
        target=Target(type="platform_ssh_key", id=str(row_id)),
        result_detail=detail,
    )


def ssh_key_created(row_id: UUID, fp: str, purpose: str = "platform") -> Event:
    """A fresh install's platform SSH key, or the commands key, was made and stored. The fingerprint and the purpose,
    never the key."""
    return _ssh_key_event(SSH_KEY_CREATED, row_id, {"fingerprint": fp, "purpose": purpose})


def ssh_key_taken_over(row_id: UUID, fp: str) -> Event:
    """The old key file was stored, its stored copy proven, and the file deleted. The fingerprint only."""
    return _ssh_key_event(SSH_KEY_TAKEN_OVER, row_id, {"fingerprint": fp})


def export_key_created(row_id: UUID, fp: str) -> Event:
    """The audit export signing key was made and stored. Its ID and fingerprint, never the key."""
    return Event(
        action=EXPORT_KEY_CREATED,
        actor=EXECUTOR,
        result=Result.SUCCESS,
        target=Target(type="audit_export_key", id=str(row_id)),
        result_detail={"key_id": str(row_id), "fingerprint": fp},
    )
