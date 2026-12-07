"""The secret-leak suite (PRD §10.3, §10.6): a value the executor injects stays out of the server's process list and
command lines while the command runs, out of every file on the server afterwards, out of the returned output in any
common form, out of every table, and out of every log record and error answer.

Each test stores a fresh canary as TEST_SECRET and runs commands through the executor's door, as a caller does."""

import asyncio
import base64
import json
import logging
import os
import subprocess
import urllib.parse
from dataclasses import dataclass
from uuid import UUID

import pytest
from conftest import owner_session
from executor_helpers import bearer, server, stored_secret
from httpx import AsyncClient, Response
from sqlalchemy import text

MARKER = "[REDACTED:TEST_SECRET]"


def forms(value: bytes) -> list[str]:
    """The value as it could show up in text: raw, base64 in both alphabets, hex in both cases, URL-encoded and
    JSON-escaped."""
    return [
        value.decode(),
        base64.b64encode(value).decode(),
        base64.urlsafe_b64encode(value).decode(),
        value.hex(),
        value.hex().upper(),
        urllib.parse.quote(value, safe=""),
        json.dumps(value.decode())[1:-1],
    ]


def assert_no_form(value: bytes, where: str, what: str) -> None:
    for form in forms(value):
        assert form not in where, what


@dataclass(frozen=True)
class Leak:
    door: AsyncClient
    server_id: UUID
    canary: bytes

    async def run(self, command: str, **fields) -> Response:
        body = {"server_id": str(self.server_id), "command": command, "secrets": ["TEST_SECRET"], **fields}
        return await self.door.post("/internal/executions", json=body, headers=bearer(), timeout=60)


@pytest.fixture
async def leak(executor_door, fake_server) -> Leak:
    """A server pinned to the fake server and a fresh canary stored as TEST_SECRET, allowed on it."""
    target = await server(fake_server, "leak-01")
    canary = b"mita42-canary-" + os.urandom(8).hex().encode()
    await stored_secret("TEST_SECRET", canary, server_id=target.id)
    return Leak(executor_door, target.id, canary)


def _ok(response: Response) -> dict:
    assert response.status_code == 200, response.status_code
    return response.json()


async def test_the_value_is_absent_from_ps_and_cmdline_while_the_command_runs(leak, fake_server):
    command = 'printf \'%s\' "$TEST_SECRET" | wc -c; sleep 4; echo "$TEST_SECRET"'
    running = asyncio.create_task(leak.run(command))
    polls: list[str] = []
    while not running.done():
        listing = await asyncio.to_thread(fake_server.exec, "ps", "-eo", "args")
        cmdlines = await asyncio.to_thread(
            fake_server.exec, "sh", "-c", "cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' ' '"
        )
        polls += [listing.stdout, cmdlines.stdout]
        await asyncio.sleep(0.2)

    answer = _ok(await running)
    assert answer["output"] == f"{len(leak.canary)}\n{MARKER}\n"
    for poll in polls:
        assert leak.canary.decode() not in poll
    assert any("timeout -k 5" in poll for poll in polls), "no poll saw the command run"


async def test_no_file_on_the_server_holds_the_value_afterwards(leak, fake_server):
    _ok(await leak.run('echo "$TEST_SECRET"; echo "$TEST_SECRET" | wc -c'))

    found = fake_server.exec("grep", "-rlF", leak.canary.decode(), "/home", "/root")
    assert found.returncode == 1, found.stdout + found.stderr
    logs = subprocess.run(["docker", "logs", fake_server.container], capture_output=True, text=True, timeout=60)
    assert logs.returncode == 0, logs.stderr
    assert_no_form(leak.canary, logs.stdout + logs.stderr, "the fake server's container log")


async def test_the_returned_output_holds_the_marker_and_no_form_of_the_value(leak):
    command = (
        'echo "$TEST_SECRET"; '
        'printf %s "$TEST_SECRET" | base64; '
        "printf %s \"$TEST_SECRET\" | od -An -tx1 | tr -d ' \\n'; echo"
    )

    answer = _ok(await leak.run(command))

    assert answer["exit_status"] == 0
    assert answer["output"].count(MARKER) == 3, answer["output"]
    assert_no_form(leak.canary, answer["output"], "the output")


async def test_no_table_holds_the_value(leak):
    _ok(await leak.run('echo "$TEST_SECRET"'))

    async with owner_session() as session:
        tables = await session.execute(
            text(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = 'public' AND table_name NOT LIKE '\\_timescaledb%' ORDER BY table_name"
            )
        )
        names = [name for (name,) in tables]
        counted: dict[str, int] = {}
        for name in names:
            rows = await session.execute(text(f'SELECT t::text FROM "{name}" t'))
            counted[name] = 0
            for (row,) in rows:
                counted[name] += 1
                assert_no_form(leak.canary, row, name)

    assert counted["audit_log"] > 0
    assert counted["secret_usage"] > 0


async def test_no_log_record_and_no_error_answer_holds_the_value(leak, fake_server, caplog):
    other = await server(fake_server, "leak-02")

    with caplog.at_level(logging.DEBUG):
        succeeded = await leak.run('echo "$TEST_SECRET"')
        refused = await leak.door.post(
            "/internal/executions",
            json={"server_id": str(other.id), "command": 'echo "$TEST_SECRET"', "secrets": ["TEST_SECRET"]},
            headers=bearer(),
        )

    assert succeeded.status_code == 200
    assert (refused.status_code, refused.json()) == (409, {"detail": "secret_not_allowed"})
    assert caplog.records, "nothing was logged"
    for record in caplog.records:
        assert_no_form(leak.canary, record.getMessage(), record.name)
        assert_no_form(leak.canary, repr(record.args), record.name)
    for response in (succeeded, refused):
        assert_no_form(leak.canary, response.text, "an answer")


async def test_a_value_printed_across_the_cap_leaves_no_part(leak):
    command = (
        "head -c 995 /dev/zero | tr '\\0' .; "
        'printf %s "$TEST_SECRET"; '
        "head -c 50000 /dev/zero | tr '\\0' ."
    )

    answer = _ok(await leak.run(command, max_output_bytes=1000))

    assert answer["truncated"] is True
    assert answer["output_bytes"] == 995 + len(leak.canary) + 50000
    output = answer["output"]
    canary = leak.canary.decode()
    parts = {canary[i:j] for i in range(len(canary)) for j in range(i + 4, len(canary) + 1)}
    assert [part for part in parts if part in output] == []


async def test_a_command_that_reads_stdin_prints_nothing_of_the_script(leak):
    answer = _ok(await leak.run("cat; echo done"))

    assert (answer["exit_status"], answer["output"]) == (0, "done\n")
