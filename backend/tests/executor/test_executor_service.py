"""The executor's flow (PRD §10.3): the checks before anything is opened, the use recorded first, then the values,
then the command on the fake server with its values on stdin and its output redacted."""

import asyncio
import hashlib
import logging
import socket
import uuid
from uuid import UUID

import asyncssh
import pytest
from conftest import owner_session
from executor_helpers import approved_ask, ask, audit_rows, server, stored_secret, usage_rows, without_bash
from pydantic import ValidationError
from sqlalchemy import func, select, text, update

from app.audit import AuditChainBusy
from app.executor import service
from app.executor.schemas import ExecutionRequest
from app.executor.service import ExecutionFailed
from app.inventory.models import Server
from app.ssh.hostkeys import openssh_line
from app.vault.backend import DatabaseSecretBackend
from app.vault.models import SealedValue

VALUE = b"correct horse battery staple"


async def _set(server_id: UUID, **values) -> None:
    async with owner_session() as session:
        await session.execute(update(Server).where(Server.id == server_id).values(**values))
        await session.commit()


# Each case makes what it needs and returns the server to ask for, the secret names and the secrets it stored.


async def _server_not_found(fake_server):
    return uuid.uuid4(), [], []


async def _not_an_ssh_server(fake_server):
    target = await server(fake_server, "win-01", os="windows")
    return target.id, [], []


async def _host_key_not_pinned(fake_server):
    target = await server(fake_server, "fresh-01")
    await _set(target.id, host_key=None, host_key_pinned_at=None)
    return target.id, [], []


async def _host_key_changed(fake_server):
    target = await server(fake_server, "flagged-01")
    await _set(target.id, host_key_changed_at=func.now())
    return target.id, [], []


async def _unknown_secret(fake_server):
    target = await server(fake_server, "web-01")
    known = await stored_secret("KNOWN", VALUE, server_id=target.id)
    return target.id, ["KNOWN", "NOPE"], [known]


async def _secret_not_exportable(fake_server):
    target = await server(fake_server, "web-01")
    secret = await stored_secret("NO_ENV", VALUE, server_id=target.id, env_var=None)
    return target.id, ["NO_ENV"], [secret]


async def _duplicate_env_var(fake_server):
    target = await server(fake_server, "web-01")
    first = await stored_secret("FIRST", VALUE, server_id=target.id, env_var="DB")
    second = await stored_secret("SECOND", VALUE, server_id=target.id, env_var="DB")
    return target.id, ["FIRST", "SECOND"], [first, second]


async def _secret_not_allowed(fake_server):
    target = await server(fake_server, "web-01")
    allowed = await stored_secret("ALLOWED", VALUE, server_id=target.id)
    elsewhere = await stored_secret("ELSEWHERE", VALUE)
    return target.id, ["ALLOWED", "ELSEWHERE"], [allowed, elsewhere]


REFUSALS = [
    (_server_not_found, 404, "server_not_found"),
    (_not_an_ssh_server, 409, "not_an_ssh_server"),
    (_host_key_not_pinned, 409, "host_key_not_pinned"),
    (_host_key_changed, 409, "host_key_changed"),
    (_unknown_secret, 409, "unknown_secret"),
    (_secret_not_exportable, 409, "secret_not_exportable"),
    (_duplicate_env_var, 409, "duplicate_env_var"),
    (_secret_not_allowed, 409, "secret_not_allowed"),
]


@pytest.mark.parametrize(("setup", "status", "reason"), REFUSALS, ids=[reason for _, _, reason in REFUSALS])
async def test_a_refused_execution_writes_its_reason_and_opens_nothing(executor, fake_server, setup, status, reason):
    server_id, names, secrets = await setup(fake_server)
    sign_ins = fake_server.sign_ins()

    # Refused before the execution's row: the basis is not looked at.
    basis = {"tool_call_id": uuid.uuid4(), "approval_id": uuid.uuid4()}

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(ask(server_id, secrets=names, tool="db_backup", **basis))

    assert (failed.value.status, failed.value.reason, str(failed.value)) == (status, reason, reason)
    [refused] = await audit_rows("execution.refused")
    assert refused.result == "failure"
    assert refused.result_detail == {
        "reason": reason,
        "secrets": names,
        "tool": "db_backup",
        "basis": {"approval_id": str(basis["approval_id"])},
        "kind": "command",
    }
    assert refused.target_id == str(server_id)
    assert await audit_rows("execution.started") == []
    for secret in secrets:
        assert await usage_rows(secret) == []
    assert fake_server.sign_ins() == sign_ins


async def test_names_match_without_regard_to_case_and_the_stored_spelling_is_used(executor, fake_server):
    target = await server(fake_server, "db-01")
    await stored_secret("Db_Backup_Password", VALUE, server_id=target.id, env_var="DB_PASSWORD")

    prepared = await executor.prepare(await approved_ask(target.id, secrets=["db_backup_password"]))

    assert prepared.names == ("Db_Backup_Password",)
    assert prepared.exports == [("DB_PASSWORD", VALUE)]
    [started] = await audit_rows("execution.started")
    assert started.result_detail["secrets"] == ["Db_Backup_Password"]


async def test_the_use_and_the_started_event_are_committed_before_any_value_is_opened(
    executor, fake_server, monkeypatch
):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)
    real_record = service.record

    async def busy(session, event):
        if event.action == "execution.started":
            raise AuditChainBusy("the audit chain stayed locked for 5s")
        return await real_record(session, event)

    async def must_not_open(self, secret_id):
        raise AssertionError("a value was opened before its use was recorded")

    monkeypatch.setattr(service, "record", busy)
    monkeypatch.setattr(DatabaseSecretBackend, "get", must_not_open)

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(await approved_ask(target.id, secrets=["DB_PASSWORD"]))

    assert (failed.value.status, failed.value.reason) == (503, "audit_unavailable")
    assert await usage_rows(secret) == []
    assert await audit_rows("execution.started") == []


async def test_started_holds_the_command_names_tool_and_limits_and_usage_rows_are_written(executor, fake_server):
    target = await server(fake_server, "db-01")
    first = await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)
    second = await stored_secret("API_TOKEN", b"another value of some length", server_id=target.id)
    command = 'mysqldump -p"$DB_PASSWORD" shop'

    request = await approved_ask(
        target.id,
        command,
        secrets=["DB_PASSWORD", "API_TOKEN"],
        tool="db_backup",
        timeout_seconds=120,
        max_output_bytes=4096,
    )
    prepared = await executor.prepare(request)

    [started] = await audit_rows("execution.started")
    assert started.result == "success"
    assert started.result_detail == {
        "command": command,
        "secrets": ["DB_PASSWORD", "API_TOKEN"],
        "tool": "db_backup",
        "timeout_seconds": 120,
        "max_output_bytes": 4096,
        "account": "megoo",
        "basis": {"approval_id": str(request.approval_id)},
        "kind": "command",
    }
    assert started.context == {
        "execution_id": str(prepared.execution_id),
        "server_group_id": str(target.server_group_id),
        "tool_call_id": str(request.tool_call_id),
        "agent_session_id": started.context["agent_session_id"],
    }
    assert started.target_id == str(target.id)
    for secret in (first, second):
        [usage] = await usage_rows(secret)
        assert (usage.server_id, usage.server_name, usage.tool) == (target.id, "db-01", "db_backup")
    assert (prepared.timeout, prepared.cap) == (120, 4096)
    assert prepared.margin == 18 * len(VALUE) + 16
    assert prepared.redactor is not None
    assert prepared.server.id == target.id


async def test_without_secrets_the_defaults_apply_and_nothing_is_opened(executor, fake_server):
    target = await server(fake_server, "web-01")

    prepared = await executor.prepare(await approved_ask(target.id, "uptime"))

    assert (prepared.names, prepared.exports, prepared.redactor, prepared.margin) == ((), [], None, 0)
    assert (prepared.timeout, prepared.cap) == (60, 1024 * 1024)
    [started] = await audit_rows("execution.started")
    assert started.result_detail["timeout_seconds"] == 60
    assert started.result_detail["max_output_bytes"] == 1024 * 1024


async def _ended_with(reason: str, secret: UUID) -> None:
    assert len(await usage_rows(secret)) == 1
    [started] = await audit_rows("execution.started")
    [finished] = await audit_rows("execution.finished")
    assert finished.result == "error"
    assert finished.result_detail == {"reason": reason, "basis": started.result_detail["basis"], "kind": "command"}
    assert finished.context == started.context


async def test_a_short_value_ends_with_value_too_short_after_the_record(executor, fake_server):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("PIN", b"1234", server_id=target.id)

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(await approved_ask(target.id, secrets=["PIN"]))

    assert (failed.value.status, failed.value.reason) == (409, "value_too_short")
    await _ended_with("value_too_short", secret)


async def test_a_value_with_nul_ends_with_value_not_exportable(executor, fake_server):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("BINARY", b"before\0after-the-nul", server_id=target.id)

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(await approved_ask(target.id, secrets=["BINARY"]))

    assert (failed.value.status, failed.value.reason) == (409, "value_not_exportable")
    assert "after-the-nul" not in str(failed.value)
    await _ended_with("value_not_exportable", secret)


async def test_a_value_that_does_not_open_ends_with_value_unreadable(executor, fake_server):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)
    async with owner_session() as session:
        await session.execute(
            update(SealedValue).where(SealedValue.secret_id == secret).values(ciphertext=b"not what was sealed")
        )
        await session.commit()

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(await approved_ask(target.id, secrets=["DB_PASSWORD"]))

    assert (failed.value.status, failed.value.reason) == (409, "value_unreadable")
    await _ended_with("value_unreadable", secret)


@pytest.mark.parametrize(
    ("fields", "reason"),
    [({"timeout_seconds": 3601}, "timeout_too_long"), ({"max_output_bytes": 1024 * 1024 + 1}, "output_cap_too_large")],
)
async def test_the_bounds_are_checked_before_anything_is_written(executor, fake_server, fields, reason):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)

    with pytest.raises(ExecutionFailed) as failed:
        await executor.prepare(await approved_ask(target.id, secrets=["DB_PASSWORD"], **fields))

    assert (failed.value.status, failed.value.reason) == (422, reason)
    for action in ("execution.refused", "execution.started", "execution.finished"):
        assert await audit_rows(action) == []
    assert await usage_rows(secret) == []


async def test_prepared_has_no_repr_of_its_values(executor, fake_server):
    target = await server(fake_server, "db-01")
    await stored_secret("DB_PASSWORD", VALUE, server_id=target.id)

    prepared = await executor.prepare(await approved_ask(target.id, secrets=["DB_PASSWORD"]))

    for text in (repr(prepared), str(prepared)):
        assert "correct horse" not in text
        assert "DB_PASSWORD" not in text


SERVER_ID = "00000000-0000-0000-0000-000000000001"
BASIS = {"tool_call_id": "00000000-0000-0000-0000-000000000002", "approval_id": "00000000-0000-0000-0000-000000000003"}


@pytest.mark.parametrize(
    "body",
    [
        {**BASIS, "server_id": SERVER_ID, "command": "true", "user": "root"},
        {**BASIS, "server_id": SERVER_ID, "command": "echo a\x00b"},
        {**BASIS, "server_id": SERVER_ID, "command": "true", "secrets": [f"S{i}" for i in range(17)]},
        {**BASIS, "server_id": SERVER_ID, "command": "true", "secrets": ["a", "A"]},
        {**BASIS, "server_id": SERVER_ID, "command": ""},
        {**BASIS, "server_id": SERVER_ID, "command": "true", "secrets": ["not a name"]},
        {**BASIS, "server_id": SERVER_ID, "command": "true", "tool": "Bad-Tool"},
        {**BASIS, "server_id": SERVER_ID, "command": "true", "timeout_seconds": 0},
        {**BASIS, "server_id": SERVER_ID, "command": "true", "max_output_bytes": 0},
    ],
    ids=["extra", "nul", "17-secrets", "same-name", "empty", "bad-name", "bad-tool", "no-time", "no-output"],
)
def test_a_request_that_does_not_fit_is_refused(body):
    with pytest.raises(ValidationError):
        ExecutionRequest.model_validate(body)


def test_a_request_with_sixteen_secrets_fits():
    request = ExecutionRequest.model_validate(
        {**BASIS, "server_id": SERVER_ID, "command": "true", "secrets": [f"S{i}" for i in range(16)]}
    )
    assert len(request.secrets) == 16


# execute(): the command runs on the fake server, its values on stdin, and the answer is redacted.

SECRET_VALUE = b"s3cr3t-for-tests-1"  # 18 bytes


async def _finished():
    [finished] = await audit_rows("execution.finished")
    return finished


async def _no_row_holds(value: bytes) -> None:
    async with owner_session() as session:
        for table in ("audit_log", "secret_usage"):
            rows = await session.execute(text(f"SELECT t::text FROM {table} t"))
            for (row,) in rows:
                assert value.decode() not in row, table


async def test_a_command_using_a_secret_runs_and_its_output_is_redacted(executor, fake_server):
    target = await server(fake_server, "db-01")
    await stored_secret("TEST_SECRET", SECRET_VALUE, server_id=target.id)

    request = await approved_ask(target.id, 'echo "$TEST_SECRET"; echo ok', secrets=["TEST_SECRET"])
    result = await executor.execute(request)

    assert result.exit_status == 0
    assert result.output == "[REDACTED:TEST_SECRET]\nok\n"
    assert (result.shell, result.timed_out, result.truncated) == ("bash", False, False)
    assert result.output_bytes == len(SECRET_VALUE) + len(b"\nok\n")
    finished = await _finished()
    assert finished.result == "success"
    assert finished.context["execution_id"] == str(result.execution_id)
    assert finished.result_detail == {
        "exit_status": 0,
        "timed_out": False,
        "shell": "bash",
        "duration_ms": result.duration_ms,
        "output_bytes": result.output_bytes,
        "truncated": False,
        "output_sha256": hashlib.sha256(result.output.encode()).hexdigest(),
        "basis": {"approval_id": str(request.approval_id)},
        "kind": "command",
    }
    await _no_row_holds(SECRET_VALUE)


async def test_a_command_without_secrets_runs(executor, fake_server):
    target = await server(fake_server, "web-01")

    result = await executor.execute(await approved_ask(target.id, "echo hello"))

    assert (result.exit_status, result.output) == (0, "hello\n")
    assert (await _finished()).result == "success"


async def test_error_output_is_mixed_in_where_it_was_printed(executor, fake_server):
    target = await server(fake_server, "web-01")

    result = await executor.execute(await approved_ask(target.id, "echo a; echo b >&2; echo c"))

    assert result.output == "a\nb\nc\n"


async def test_a_non_zero_exit_is_a_failure_event(executor, fake_server):
    target = await server(fake_server, "web-01")

    result = await executor.execute(await approved_ask(target.id, "exit 7"))

    assert (result.exit_status, result.timed_out) == (7, False)
    finished = await _finished()
    assert (finished.result, finished.result_detail["exit_status"]) == ("failure", 7)


async def test_a_timeout_is_reported(executor, fake_server):
    target = await server(fake_server, "web-01")

    result = await executor.execute(await approved_ask(target.id, "sleep 30", timeout_seconds=1))

    assert (result.exit_status, result.timed_out) == (124, True)
    assert result.duration_ms >= 1000
    finished = await _finished()
    assert finished.result == "failure"
    assert finished.result_detail["timed_out"] is True


async def test_a_long_output_is_cut_and_marked(executor, fake_server):
    target = await server(fake_server, "web-01")

    result = await executor.execute(
        await approved_ask(target.id, "head -c 300000 /dev/zero | tr '\\0' x", max_output_bytes=1000)
    )

    assert result.output == "x" * 1000
    assert (result.truncated, result.output_bytes, result.exit_status) == (True, 300000, 0)
    detail = (await _finished()).result_detail
    assert (detail["truncated"], detail["output_bytes"]) == (True, 300000)
    assert detail["output_sha256"] == hashlib.sha256(b"x" * 1000).hexdigest()


async def test_sh_runs_where_bash_is_missing(executor, fake_server):
    target = await server(fake_server, "ops-01", username="ops")

    with without_bash(fake_server):
        result = await executor.execute(await approved_ask(target.id, "echo $0"))

    assert (result.shell, result.exit_status) == ("sh", 0)
    assert (await _finished()).result_detail["shell"] == "sh"


async def test_no_timeout_command_ends_with_timeout_unavailable(executor, fake_server):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("TEST_SECRET", SECRET_VALUE, server_id=target.id)

    with fake_server.hidden("/usr/bin/timeout"), pytest.raises(ExecutionFailed) as failed:
        await executor.execute(await approved_ask(target.id, 'echo "$TEST_SECRET"', secrets=["TEST_SECRET"]))

    assert (failed.value.status, failed.value.reason) == (409, "timeout_unavailable")
    await _ended_with("timeout_unavailable", secret)


async def test_a_host_key_change_flags_the_server(executor, fake_server):
    target = await server(fake_server, "db-01")
    await _set(target.id, host_key=openssh_line(asyncssh.generate_private_key("ssh-ed25519")))

    with pytest.raises(ExecutionFailed) as failed:
        await executor.execute(await approved_ask(target.id, "true"))

    assert (failed.value.status, failed.value.reason) == (502, "host_key_changed")
    async with owner_session() as session:
        flagged = await session.scalar(select(Server.host_key_changed_at).where(Server.id == target.id))
    assert flagged is not None
    [mismatch] = await audit_rows("server.host_key_mismatch")
    assert mismatch.target_id == str(target.id)
    finished = await _finished()
    assert (finished.result, finished.result_detail["reason"]) == ("error", "host_key_changed")


@pytest.mark.parametrize(
    ("error", "reason"), [(ValueError("bad argument"), "internal_error"), (asyncio.CancelledError(), "cancelled")]
)
async def test_an_unexpected_end_after_the_record_still_writes_finished(
    executor, fake_server, monkeypatch, error, reason
):
    target = await server(fake_server, "db-01")
    secret = await stored_secret("TEST_SECRET", SECRET_VALUE, server_id=target.id)

    async def fails(*args, **kwargs):
        raise error

    monkeypatch.setattr(service.client, "run_stdin_script", fails)
    with pytest.raises(type(error)):
        await executor.execute(await approved_ask(target.id, 'echo "$TEST_SECRET"', secrets=["TEST_SECRET"]))

    await _ended_with(reason, secret)


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_an_unreachable_server_is_502(executor, fake_server):
    target = await server(fake_server, "gone-01")
    await _set(target.id, address="127.0.0.1", port=_closed_port())

    with pytest.raises(ExecutionFailed) as failed:
        await executor.execute(await approved_ask(target.id, "true"))

    assert (failed.value.status, failed.value.reason) == (502, "unreachable")
    finished = await _finished()
    assert (finished.result, finished.result_detail["reason"]) == ("error", "unreachable")


async def test_the_log_holds_no_value_and_no_output(executor, fake_server, caplog):
    target = await server(fake_server, "db-01")
    await stored_secret("TEST_SECRET", SECRET_VALUE, server_id=target.id)

    with caplog.at_level(logging.DEBUG):
        # The output's last line is computed on the server, so the command's text does not hold it.
        result = await executor.execute(
            await approved_ask(target.id, 'echo "$TEST_SECRET"; echo out-$((6*7))-put', secrets=["TEST_SECRET"])
        )

    assert result.output == "[REDACTED:TEST_SECRET]\nout-42-put\n"
    lines = [record.getMessage() for record in caplog.records]
    assert any(str(result.execution_id) in line and "TEST_SECRET" in line for line in lines), lines
    for line in lines:
        assert SECRET_VALUE.decode() not in line
        assert "out-42-put" not in line
        assert "REDACTED" not in line
