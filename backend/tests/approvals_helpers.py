"""Shared helpers of the approval-bypass suite: the rows an execution needs, inserted as the owner or as a role."""

from collections.abc import Sequence
from uuid import UUID, uuid4

from conftest import owner_session
from sqlalchemy import text
from vault_helpers import make_group, make_server  # noqa: F401  (re-exported for the suite)

from app.core.db_roles import API_ROLE, EXECUTOR_ROLE, GATEWAY_ROLE

CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"
INSUFFICIENT_PRIVILEGE = "42501"


async def as_role(sql: str, params: dict | None = None, role: str | None = None):
    """Runs one statement in its own transaction, as `role` (SET LOCAL ROLE) or as the owner when None, commits,
    and returns the result's first column of the first row, or None."""
    async with owner_session() as session:
        if role is not None:
            await session.execute(text(f"SET LOCAL ROLE {role}"))
        result = await session.execute(text(sql), params or {})
        value = result.scalar() if result.returns_rows else None
        await session.commit()
    return value


async def make_user(email: str) -> UUID:
    """Inserts a person as the owner and returns their ID."""
    return await as_role(
        "INSERT INTO users (id, email, name, password_changed_at)"
        " VALUES (gen_random_uuid(), :email, :email, now()) RETURNING id",
        {"email": email},
    )


async def make_tool_call(user_id: UUID, risk_class: str = "change", session_id: UUID | None = None) -> UUID:
    """Inserts one pending tool call as the owner, in the agent session or in a new one of the person, and returns the
    call's ID."""
    session_id = session_id or await as_role(
        "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model)"
        " VALUES (gen_random_uuid(), :user, 'probe', 'litellm', 'probe-model') RETURNING id",
        {"user": user_id},
    )
    return await as_role(
        "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
        " VALUES (gen_random_uuid(), :session, 'run_command', '{}', :risk_class, 'pending') RETURNING id",
        {"session": session_id, "risk_class": risk_class},
    )


async def end_tool_call(tool_call_id: UUID, state: str, detail: str) -> None:
    """Ends the tool call as the owner, as the gateway ends one: its state, detail and finish time."""
    await as_role(
        "UPDATE tool_calls SET state = :state, detail = :detail, finished_at = now() WHERE id = :id",
        {"id": tool_call_id, "state": state, "detail": detail},
    )


async def make_approval(
    tool_call_id: UUID,
    server_id: UUID | None,
    command: str,
    secret_names: Sequence[str] = (),
    *,
    risk_class: str = "change",
    kind: str = "command",
    role: str | None = GATEWAY_ROLE,
    expires_in: str = "15 minutes",
    step: int = 1,
    server_name: str = "probe",
    replaces_id: UUID | None = None,
    edited_by_id: UUID | None = None,
) -> UUID:
    """Inserts a pending approval as `role` and returns its ID. It sends an empty hash: the trigger replaces it. A
    negative interval ('-1 minute') makes one already past its expiry. An edited command's row names the row it
    replaces and who edited it."""
    return await as_role(
        "INSERT INTO approvals (id, tool_call_id, step, server_id, server_name, command, secret_names, risk_class,"
        " kind, request_hash, expires_at, replaces_id, edited_by_id)"
        " VALUES (gen_random_uuid(), :tool_call, :step, :server, :server_name, :command, CAST(:names AS text[]),"
        " :risk_class, :kind, '\\x'::bytea, now() + CAST(CAST(:expires_in AS text) AS interval), :replaces,"
        " :edited_by) RETURNING id",
        {
            "tool_call": tool_call_id,
            "step": step,
            "server": server_id,
            "server_name": server_name,
            "command": command,
            "names": list(secret_names),
            "risk_class": risk_class,
            "kind": kind,
            "expires_in": expires_in,
            "replaces": replaces_id,
            "edited_by": edited_by_id,
        },
        role,
    )


async def approve(
    approval_id: UUID, approver_id: UUID, *, second_approver_id: UUID | None = None, second_factor: bool = False
) -> None:
    """Approves the approval as the API role, with a second approver or a second factor when given."""
    await as_role(
        "UPDATE approvals SET state = 'approved', approver_id = :approver, approved_at = now(), decided_at = now(),"
        " second_approver_id = :second,"
        " second_approved_at = CASE WHEN CAST(:second AS uuid) IS NULL THEN NULL ELSE now() END,"
        " second_factor_at = CASE WHEN :factor THEN now() END"
        " WHERE id = :id",
        {"id": approval_id, "approver": approver_id, "second": second_approver_id, "factor": second_factor},
        API_ROLE,
    )


async def decide(approval_id: UUID, state: str, by: UUID) -> None:
    """Decides the approval as the API role: 'rejected' by `by` with a reason, or 'expired' and 'replaced' with only the
    state and the time."""
    if state == "rejected":
        await as_role(
            "UPDATE approvals SET state = 'rejected', rejected_by_id = :by, reason = 'Not now', decided_at = now()"
            " WHERE id = :id",
            {"id": approval_id, "by": by},
            API_ROLE,
        )
    else:
        await as_role(
            "UPDATE approvals SET state = :state, decided_at = now() WHERE id = :id",
            {"id": approval_id, "state": state},
            API_ROLE,
        )


async def request_hash(approval_id: UUID) -> bytes:
    """The approval's stored request hash, read as the owner."""
    return await as_role("SELECT request_hash FROM approvals WHERE id = :id", {"id": approval_id})


async def sql_hash(server_id: UUID | None, command: str, secret_names: Sequence[str]) -> bytes:
    """What approval_request_hash() computes for the server, command and secret names, as the owner."""
    return await as_role(
        "SELECT approval_request_hash(CAST(:server AS uuid), :command, CAST(:names AS text[]))",
        {"server": server_id, "command": command, "names": list(secret_names)},
    )


async def make_allowlist_entry(server_id: UUID | None, command: str, created_by_id: UUID) -> UUID:
    """Inserts an allowlist entry for the server as the API role and returns its ID."""
    return await as_role(
        "INSERT INTO command_allowlist (id, server_id, server_name, command, created_by_id)"
        " VALUES (gen_random_uuid(), :server, 'probe', :command, :by) RETURNING id",
        {"server": server_id, "command": command, "by": created_by_id},
        API_ROLE,
    )


async def insert_execution(
    *,
    server_id: UUID | None,
    command: str,
    secret_names: Sequence[str] = (),
    approval_id: UUID | None = None,
    allowlist_id: UUID | None = None,
    tool_call_id: UUID | None = None,
    kind: str = "command",
    server_name: str = "probe",
    role: str | None = EXECUTOR_ROLE,
) -> UUID:
    """Inserts an execution as `role`, or as the owner when None, and returns its ID. Without `tool_call_id` it takes
    the approval's tool call, or makes one of a new person (an allowlist entry, or an approval that does not exist)."""
    if tool_call_id is None and approval_id is not None:
        tool_call_id = await as_role("SELECT tool_call_id FROM approvals WHERE id = :id", {"id": approval_id})
    if tool_call_id is None:
        tool_call_id = await make_tool_call(await make_user(f"probe-{uuid4()}@example.com"), risk_class="server_read")
    return await as_role(
        "INSERT INTO executions (id, approval_id, allowlist_id, tool_call_id, kind, server_id, server_name, command,"
        " secret_names)"
        " VALUES (gen_random_uuid(), :approval, :allowlist, :tool_call, :kind, :server, :server_name, :command,"
        " CAST(:names AS text[])) RETURNING id",
        {
            "approval": approval_id,
            "allowlist": allowlist_id,
            "tool_call": tool_call_id,
            "kind": kind,
            "server": server_id,
            "server_name": server_name,
            "command": command,
            "names": list(secret_names),
        },
        role,
    )
