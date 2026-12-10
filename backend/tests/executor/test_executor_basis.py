"""The basis at the executor's door (MITA-47): each execution names its approval or allowlist entry and its tool call,
and its row goes in with its secret uses and execution.started before any value is opened. The database's trigger
decides: a refused row is recorded as execution.refused with the trigger's reason, and nothing is opened or run."""

import socket
import uuid
from uuid import UUID

import pytest
from approvals_helpers import (
    API_ROLE,
    as_role,
    insert_execution,
    make_allowlist_entry,
    make_approval,
    make_tool_call,
    make_user,
)
from conftest import owner_session
from executor_helpers import approved, approved_ask, ask, audit_rows, bearer, server, stored_secret
from sqlalchemy import text, update

from app.executor.service import ExecutionFailed, close_unfinished
from app.inventory.models import Server
from app.vault.backend import DatabaseSecretBackend

VALUE = b"correct horse battery staple"


async def _executions() -> list:
    async with owner_session() as session:
        rows = await session.execute(
            text(
                "SELECT id, approval_id, allowlist_id, tool_call_id, kind, server_id, server_name, command,"
                " secret_names FROM executions"
            )
        )
        return list(rows)


async def _usage() -> list:
    async with owner_session() as session:
        return list(await session.execute(text("SELECT secret_id, execution_id FROM secret_usage")))


async def _openings() -> int:
    async with owner_session() as session:
        return await session.scalar(text("SELECT count(*) FROM vault_openings"))


async def _result(execution_id: UUID):
    """The execution's result columns, read as the owner."""
    async with owner_session() as session:
        return (
            await session.execute(
                text(
                    "SELECT exit_status, timed_out, error, output, output_bytes, truncated, duration_ms, shell,"
                    " finished_at FROM executions WHERE id = :id"
                ),
                {"id": execution_id},
            )
        ).one()


async def _person_of(tool_call_id: UUID) -> tuple[str, str, str]:
    """The tool call's person (ID and name) and agent session, read as the owner."""
    async with owner_session() as session:
        row = (
            await session.execute(
                text(
                    "SELECT u.id, u.name, s.id AS session_id FROM tool_calls t JOIN agent_sessions s"
                    " ON s.id = t.session_id JOIN users u ON u.id = s.user_id WHERE t.id = :id"
                ),
                {"id": tool_call_id},
            )
        ).one()
    return str(row.id), row.name, str(row.session_id)


async def test_an_approved_execution_runs_and_leaves_its_row_with_the_basis(executor_door, fake_server):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("Db_Password", VALUE, server_id=target.id)
    command = 'echo "$Db_Password"; echo ok'
    tool_call_id, approval_id = await approved(target.id, command, ["Db_Password"])

    body = {
        "server_id": str(target.id),
        "command": command,
        "secrets": ["db_password"],
        "tool_call_id": str(tool_call_id),
        "approval_id": str(approval_id),
    }
    response = await executor_door.post("/internal/executions", json=body, headers=bearer(), timeout=60)

    assert response.status_code == 200, response.text
    answer = response.json()
    assert (answer["kind"], answer["error"], answer["output"]) == ("command", None, "[REDACTED:Db_Password]\nok\n")
    [row] = await _executions()
    assert row.id == UUID(answer["execution_id"])
    assert (row.approval_id, row.allowlist_id, row.tool_call_id, row.kind) == (
        approval_id,
        None,
        tool_call_id,
        "command",
    )
    assert (row.server_id, row.server_name, row.command, row.secret_names) == (
        target.id,
        "db-01",
        command,
        ["Db_Password"],
    )
    assert await _usage() == [(secret, row.id)]


async def test_started_names_the_basis_the_kind_and_the_person_asked_for(executor, fake_server):
    target = await server(fake_server, "web-01")
    tool_call_id, approval_id = await approved(target.id, "uptime")
    person_id, person_name, session_id = await _person_of(tool_call_id)

    prepared = await executor.prepare(ask(target.id, "uptime", tool_call_id=tool_call_id, approval_id=approval_id))

    [started] = await audit_rows("execution.started")
    assert started.result_detail["basis"] == {"approval_id": str(approval_id)}
    assert started.result_detail["kind"] == "command"
    assert started.result_detail["account"] == "megoo"
    assert started.context == {
        "execution_id": str(prepared.execution_id),
        "server_group_id": str(target.server_group_id),
        "tool_call_id": str(tool_call_id),
        "agent_session_id": session_id,
    }
    async with owner_session() as session:
        on_behalf_of = (
            await session.execute(
                text("SELECT on_behalf_of_id, on_behalf_of_name FROM audit_log WHERE action = 'execution.started'")
            )
        ).one()
    assert tuple(on_behalf_of) == (person_id, person_name)


# Each case makes the basis the door is asked on, for the server `target`, the command "uptime" and, on an approval,
# the secret DB_PASSWORD, and returns the request's basis fields. The trigger's reason follows.

SECRETS = ["DB_PASSWORD"]


async def _approval_missing(fake_server, target):
    tool_call_id, _ = await approved(target.id, "uptime", SECRETS)
    return {"tool_call_id": tool_call_id, "approval_id": uuid.uuid4()}


async def _allowlist_missing(fake_server, target):
    tool_call_id, _ = await approved(target.id, "uptime", SECRETS)
    return {"tool_call_id": tool_call_id, "allowlist_id": uuid.uuid4()}


async def _approval_pending(fake_server, target):
    tool_call_id = await make_tool_call(await make_user("pending@example.com"))
    approval_id = await make_approval(tool_call_id, target.id, "uptime", SECRETS)
    return {"tool_call_id": tool_call_id, "approval_id": approval_id}


async def _approval_expired(fake_server, target):
    person = await make_user("late@example.com")
    tool_call_id = await make_tool_call(person)
    approval_id = await make_approval(tool_call_id, target.id, "uptime", SECRETS, expires_in="-1 minute")
    await as_role(
        "UPDATE approvals SET state = 'approved', approver_id = :p, approved_at = now(), decided_at = now()"
        " WHERE id = :id",
        {"id": approval_id, "p": person},
        API_ROLE,
    )
    return {"tool_call_id": tool_call_id, "approval_id": approval_id}


async def _another_command(fake_server, target):
    tool_call_id, approval_id = await approved(target.id, "uptime -p", SECRETS)
    return {"tool_call_id": tool_call_id, "approval_id": approval_id}


async def _another_server(fake_server, target):
    other = await server(fake_server, "other-01")
    tool_call_id, approval_id = await approved(other.id, "uptime", SECRETS)
    return {"tool_call_id": tool_call_id, "approval_id": approval_id}


async def _another_kind(fake_server, target):
    tool_call_id, approval_id = await approved(target.id, "uptime", SECRETS, kind="file_write")
    return {"tool_call_id": tool_call_id, "approval_id": approval_id}


async def _another_tool_call(fake_server, target):
    _, approval_id = await approved(target.id, "uptime", SECRETS)
    other_call, _ = await approved(target.id, "uptime", SECRETS)
    return {"tool_call_id": other_call, "approval_id": approval_id}


async def _allowlist_removed(fake_server, target):
    person = await make_user("remover@example.com")
    entry = await make_allowlist_entry(target.id, "uptime", person)
    await as_role(
        "UPDATE command_allowlist SET removed_at = now(), removed_by_id = :p WHERE id = :id",
        {"id": entry, "p": person},
        API_ROLE,
    )
    tool_call_id = await make_tool_call(person, risk_class="server_read")
    return {"tool_call_id": tool_call_id, "allowlist_id": entry}


async def _allowlist_other_command(fake_server, target):
    person = await make_user("lister@example.com")
    entry = await make_allowlist_entry(target.id, "uptime -p", person)
    tool_call_id = await make_tool_call(person, risk_class="server_read")
    return {"tool_call_id": tool_call_id, "allowlist_id": entry}


async def _tool_call_missing(fake_server, target):
    entry = await make_allowlist_entry(target.id, "uptime", await make_user("lister@example.com"))
    return {"tool_call_id": uuid.uuid4(), "allowlist_id": entry}


REFUSALS = [
    (_approval_missing, "approval_missing"),
    (_allowlist_missing, "allowlist_missing"),
    (_approval_pending, "approval_pending"),
    (_approval_expired, "approval_expired"),
    (_another_command, "approval_mismatch"),
    (_another_server, "approval_mismatch"),
    (_another_kind, "approval_mismatch"),
    (_another_tool_call, "approval_mismatch"),
    (_allowlist_removed, "allowlist_removed"),
    (_allowlist_other_command, "allowlist_mismatch"),
    (_tool_call_missing, "tool_call_missing"),
]


@pytest.mark.parametrize(("setup", "why"), REFUSALS, ids=[setup.__name__.strip("_") for setup, _ in REFUSALS])
async def test_a_refused_basis_answers_409_and_opens_and_runs_nothing(
    executor_door, fake_server, monkeypatch, setup, why
):
    target = await server(fake_server, "web-01")
    await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)
    basis = await setup(fake_server, target)
    secrets = SECRETS if "approval_id" in basis else []

    async def must_not_open(self, secret_id):
        raise AssertionError("a value was opened for a refused execution")

    monkeypatch.setattr(DatabaseSecretBackend, "get", must_not_open)
    openings, sign_ins = await _openings(), fake_server.sign_ins()
    body = {"server_id": str(target.id), "command": "uptime", "secrets": secrets}
    body.update({name: str(value) for name, value in basis.items()})
    response = await executor_door.post("/internal/executions", json=body, headers=bearer())

    assert (response.status_code, response.json()) == (409, {"detail": {"reason": "not_approved", "why": why}})
    [refused] = await audit_rows("execution.refused")
    assert refused.result == "failure"
    assert (refused.result_detail["reason"], refused.result_detail["why"]) == ("not_approved", why)
    assert refused.context["tool_call_id"] == str(basis["tool_call_id"])
    assert await audit_rows("execution.started") == []
    assert await _executions() == []
    assert await _usage() == []
    assert await _openings() == openings
    assert fake_server.sign_ins() == sign_ins


async def test_an_approval_used_twice_is_refused_the_second_time(executor, executor_door, fake_server):
    target = await server(fake_server, "web-01")
    tool_call_id, approval_id = await approved(target.id, "uptime")
    body = {
        "server_id": str(target.id),
        "command": "uptime",
        "tool_call_id": str(tool_call_id),
        "approval_id": str(approval_id),
    }

    first = await executor_door.post("/internal/executions", json=body, headers=bearer(), timeout=60)
    second = await executor_door.post("/internal/executions", json=body, headers=bearer(), timeout=60)

    assert first.status_code == 200, first.text
    assert (second.status_code, second.json()) == (409, {"detail": "approval_used"})
    [refused] = await audit_rows("execution.refused")
    assert refused.result_detail["reason"] == "approval_used"
    assert len(await _executions()) == 1


async def test_a_live_allowlist_entry_runs_a_command_without_secrets(executor, fake_server):
    target = await server(fake_server, "web-01")
    person = await make_user("lister@example.com")
    entry = await make_allowlist_entry(target.id, "echo listed", person)
    tool_call_id = await make_tool_call(person, risk_class="server_read")

    result = await executor.execute(ask(target.id, "echo listed", tool_call_id=tool_call_id, allowlist_id=entry))

    assert (result.exit_status, result.output) == (0, "listed\n")
    [row] = await _executions()
    assert (row.approval_id, row.allowlist_id, row.tool_call_id) == (None, entry, tool_call_id)
    [started] = await audit_rows("execution.started")
    assert started.result_detail["basis"] == {"allowlist_id": str(entry)}


async def test_an_allowlist_entry_with_a_secret_named_is_refused(executor, fake_server):
    target = await server(fake_server, "web-01")
    await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)
    person = await make_user("lister@example.com")
    entry = await make_allowlist_entry(target.id, "uptime", person)
    tool_call_id = await make_tool_call(person, risk_class="server_read")
    sign_ins = fake_server.sign_ins()

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(
            ask(target.id, "uptime", ["DB_PASSWORD"], tool_call_id=tool_call_id, allowlist_id=entry)
        )

    assert (failed.value.status, failed.value.reason, failed.value.why) == (409, "not_approved", "allowlist_mismatch")
    assert await _executions() == []
    assert await _usage() == []
    assert fake_server.sign_ins() == sign_ins


@pytest.mark.parametrize(
    "basis",
    [{}, {"approval_id": str(uuid.uuid4()), "allowlist_id": str(uuid.uuid4())}],
    ids=["none", "both"],
)
async def test_a_request_needs_exactly_one_basis(executor_door, basis):
    body = {"server_id": str(uuid.uuid4()), "command": "true", "tool_call_id": str(uuid.uuid4()), **basis}

    response = await executor_door.post("/internal/executions", json=body, headers=bearer())

    assert response.status_code == 422


async def test_a_file_write_names_no_secret(executor_door):
    body = {
        "server_id": str(uuid.uuid4()),
        "command": "{}",
        "kind": "file_write",
        "secrets": ["DB_PASSWORD"],
        "tool_call_id": str(uuid.uuid4()),
        "approval_id": str(uuid.uuid4()),
    }

    response = await executor_door.post("/internal/executions", json=body, headers=bearer())

    assert response.status_code == 422


async def test_the_result_is_stored_on_the_execution(executor, fake_server):
    target = await server(fake_server, "db-01")
    await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)
    command = 'echo "$DB_PASSWORD"; echo done'

    result = await executor.execute(await approved_ask(target.id, command, ["DB_PASSWORD"]))

    row = await _result(result.execution_id)
    assert (row.exit_status, row.timed_out, row.error) == (0, False, None)
    assert row.output == result.output == "[REDACTED:DB_PASSWORD]\ndone\n"
    assert VALUE.decode() not in row.output
    assert (row.output_bytes, row.truncated) == (result.output_bytes, False)
    assert (row.duration_ms, row.shell) == (result.duration_ms, result.shell)
    assert row.shell in ("bash", "sh")
    assert row.finished_at is not None
    [finished] = await audit_rows("execution.finished")
    assert finished.context["execution_id"] == str(result.execution_id)


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_a_failure_after_the_insert_is_stored_as_error(executor, fake_server):
    target = await server(fake_server, "gone-01")
    request = await approved_ask(target.id, "true")
    async with owner_session() as session:
        await session.execute(
            update(Server).where(Server.id == target.id).values(address="127.0.0.1", port=_closed_port())
        )
        await session.commit()

    with pytest.raises(ExecutionFailed) as failed:
        await executor.execute(request)

    assert failed.value.reason == "unreachable"
    [row] = await _executions()
    result = await _result(row.id)
    assert (result.error, result.exit_status, result.output, result.shell) == ("unreachable", None, None, None)
    assert result.finished_at is not None


async def test_a_nul_byte_in_the_output_is_stored_replaced(executor, fake_server):
    target = await server(fake_server, "web-01")

    result = await executor.execute(await approved_ask(target.id, "printf 'a\\000b'"))

    assert (await _result(result.execution_id)).output == "a\ufffdb"
    assert result.output == "a\ufffdb"


async def test_unfinished_executions_are_closed_at_start(executor, executor_sessions, fake_server):
    target = await server(fake_server, "web-01")
    tool_call_id, approval_id = await approved(target.id, "uptime")
    execution_id = await insert_execution(
        server_id=target.id, command="uptime", approval_id=approval_id, tool_call_id=tool_call_id, role=None
    )

    assert await close_unfinished(executor_sessions) == 1

    row = await _result(execution_id)
    assert (row.error, row.exit_status) == ("interrupted", None)
    assert row.finished_at is not None
    [finished] = await audit_rows("execution.finished")
    assert (finished.result, finished.result_detail["reason"]) == ("error", "interrupted")
    assert finished.result_detail["basis"] == {"approval_id": str(approval_id)}
    assert (finished.context["execution_id"], finished.context["tool_call_id"]) == (
        str(execution_id),
        str(tool_call_id),
    )
    assert finished.target_id == str(target.id)
    assert await close_unfinished(executor_sessions) == 0


async def _running_as(fake_server, name: str, account: str) -> Server:
    """A server pinned to the fake server whose commands run as the command account `account`."""
    target = await server(fake_server, name)
    settings = {"username": "megoo", "terminal_accounts": [], "vnc_port": None, "command_account": account}
    async with owner_session() as session:
        await session.execute(update(Server).where(Server.id == target.id).values(connection_settings=settings))
        await session.commit()
    return target


async def test_commands_run_as_the_command_account_with_full_sudo(executor, fake_server):
    target = await _running_as(fake_server, "run-01", "megoo-run")

    result = await executor.execute(await approved_ask(target.id, "id -un; sudo -n id -u"))

    assert (result.exit_status, result.output) == (0, "megoo-run\n0\n")
    [started] = await audit_rows("execution.started")
    assert started.result_detail["account"] == "megoo-run"


async def test_a_command_account_that_refuses_the_commands_key_ends_with_key_refused(executor, fake_server):
    # ops accepts only the platform's key.
    target = await _running_as(fake_server, "run-02", "ops")
    request = await approved_ask(target.id, "true")

    with pytest.raises(ExecutionFailed) as failed:
        await executor.execute(request)

    assert failed.value.reason == "key_refused"
    [row] = await _executions()
    assert (await _result(row.id)).error == "key_refused"
