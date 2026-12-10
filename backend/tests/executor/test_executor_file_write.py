"""A file write on the fake server (MITA-47): the executor reads the file, applies the approved edits, writes a
temporary file beside it with the old owner and mode and renames it, and answers the unified diff with both hashes.
Each refusal leaves the file as it was. The new content travels on stdin, never in a command line."""

import asyncio
import hashlib
import json
import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from conftest import owner_session
from executor_helpers import approved, ask, audit_rows, server
from sqlalchemy import text

from app.executor import files
from app.executor.files import canonical
from app.executor.schemas import ExecutionResult
from app.executor.service import ExecutionFailed

TEXT = "listen = 80\nworkers = 2\n"


@pytest.fixture
def folder(fake_server) -> Iterator[str]:
    """A folder of its own in megoo's home, removed afterwards."""
    path = f"/home/megoo/fw-{uuid4().hex}"
    made = fake_server.exec("mkdir", path, user="megoo")
    assert made.returncode == 0, made.stderr
    yield path
    fake_server.exec("rm", "-rf", path)


def _put(fake_server, path: str, text: str, mode: str = "0644", user: str | None = "megoo") -> None:
    made = fake_server.exec("sh", "-c", 'cat > "$1" && chmod "$2" "$1"', "sh", path, mode, input=text, user=user)
    assert made.returncode == 0, made.stderr


def _cat(fake_server, path: str) -> str:
    return fake_server.exec("cat", path).stdout


def _stat(fake_server, path: str) -> str:
    return fake_server.exec("stat", "-c", "%U %a", path).stdout.strip()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def _write(executor, fake_server, text: str) -> ExecutionResult:
    target = await server(fake_server, f"files-{uuid4().hex[:8]}")
    tool_call_id, approval_id = await approved(target.id, text, kind="file_write")
    request = ask(target.id, text, tool_call_id=tool_call_id, approval_id=approval_id, kind="file_write")
    return await executor.execute(request)


async def test_a_text_that_is_not_a_file_write_is_refused_before_anything_is_recorded(executor, fake_server):
    target = await server(fake_server, "files-bad")
    bad = '{"as_root":false,"edits":[{"new":"y","old":"x"}],"path":"relative"}'
    tool_call_id, approval_id = await approved(target.id, bad, kind="file_write")

    with pytest.raises(ExecutionFailed) as failed:
        await executor.execute(
            ask(target.id, bad, tool_call_id=tool_call_id, approval_id=approval_id, kind="file_write")
        )

    assert (failed.value.status, failed.value.reason) == (422, "bad_file_write")
    async with owner_session() as session:
        assert await session.scalar(text("SELECT count(*) FROM executions")) == 0
    assert await audit_rows("execution.refused") == []


async def test_a_path_with_a_newline_creates_nothing(executor, fake_server, folder):
    target = await server(fake_server, "files-newline")
    bad = canonical(f"{folder}/x new\nfoo", False, content="z\n")
    tool_call_id, approval_id = await approved(target.id, bad, kind="file_write")

    with pytest.raises(ExecutionFailed) as failed:
        await executor.execute(
            ask(target.id, bad, tool_call_id=tool_call_id, approval_id=approval_id, kind="file_write")
        )

    assert (failed.value.status, failed.value.reason) == (422, "bad_file_write")
    assert fake_server.exec("sh", "-c", 'ls -A "$1"', "sh", folder).stdout == ""


def _make_newline_name(fake_server, folder: str, kind: str) -> None:
    """In the folder: `real` (a file holding TEXT, or a folder) and `real<newline>` beside it, and `link` to the
    latter. A resolved path read as text without its newline would be `real`."""
    script = (
        'cd "$1" && nl="$(printf "\\nx")" && nl="${nl%x}"'
        ' && if [ "$2" = file ]; then printf "%s" "$3" > real && printf "%s" "$3" > "real$nl";'
        ' else mkdir real "real$nl"; fi && ln -s "$1/real$nl" link'
    )
    made = fake_server.exec("sh", "-c", script, "sh", folder, kind, TEXT, user="megoo")
    assert made.returncode == 0, made.stderr


async def test_a_link_to_a_name_with_a_newline_writes_nothing(executor, fake_server, folder):
    _make_newline_name(fake_server, folder, "file")

    result = await _write(executor, fake_server, canonical(f"{folder}/link", False, edits=[("80", "81")]))

    assert (result.error, result.exit_status) == ("not_a_regular_file", None)
    assert _cat(fake_server, f"{folder}/real") == TEXT
    assert fake_server.exec("sh", "-c", 'cat "$1"/real?', "sh", folder).stdout == TEXT


async def test_a_new_file_in_a_folder_with_a_newline_is_not_made(executor, fake_server, folder):
    _make_newline_name(fake_server, folder, "folder")

    result = await _write(executor, fake_server, canonical(f"{folder}/link/new.txt", False, content="z\n"))

    assert (result.error, result.exit_status) == ("file_not_found", None)
    listing = fake_server.exec("sh", "-c", 'ls -A "$1"/real "$1"/real?', "sh", folder).stdout
    assert "new.txt" not in listing


async def test_the_write_gets_only_the_time_the_read_left(executor, fake_server, folder, monkeypatch):
    path = f"{folder}/app.conf"
    _put(fake_server, path, TEXT)
    real_run = files.client.run_stdin_script
    timeouts: list[int] = []

    async def slow_run(conn, shell, script, *, timeout, keep):
        timeouts.append(timeout)
        result = await real_run(conn, shell, script, timeout=timeout, keep=keep)
        await asyncio.sleep(2.2)
        return result

    monkeypatch.setattr(files.client, "run_stdin_script", slow_run)
    text_ = canonical(path, False, edits=[("80", "81")])
    target = await server(fake_server, "files-time")
    tool_call_id, approval_id = await approved(target.id, text_, kind="file_write")

    result = await executor.execute(
        ask(target.id, text_, tool_call_id=tool_call_id, approval_id=approval_id, kind="file_write", timeout_seconds=5)
    )

    assert result.error is None
    assert timeouts[0] == 5
    assert timeouts[1] <= 3


async def test_an_edit_keeps_the_owner_and_mode_and_answers_the_diff(executor, fake_server, folder):
    path = f"{folder}/app.conf"
    _put(fake_server, path, TEXT, "0640")

    result = await _write(executor, fake_server, canonical(path, False, edits=[("listen = 80", "listen = 8080")]))

    new = "listen = 8080\nworkers = 2\n"
    assert (result.kind, result.error, result.exit_status, result.shell) == ("file_write", None, 0, "bash")
    assert _cat(fake_server, path) == new
    assert _stat(fake_server, path) == "megoo 640"
    assert result.output == (
        f"--- a{path}\tsha256:{_sha(TEXT)}\n"
        f"+++ b{path}\tsha256:{_sha(new)}\n"
        "@@ -1,2 +1,2 @@\n"
        "-listen = 80\n"
        "+listen = 8080\n"
        " workers = 2\n"
    )
    assert (result.output_bytes, result.truncated) == (len(result.output.encode()), False)
    leftovers = fake_server.exec("sh", "-c", 'ls -A "$1"', "sh", folder).stdout.split()
    assert leftovers == ["app.conf"]


async def test_the_diff_marks_a_last_line_without_a_newline(executor, fake_server, folder):
    path = f"{folder}/bare.conf"
    _put(fake_server, path, "a = 1")

    result = await _write(executor, fake_server, canonical(path, False, edits=[("1", "2")]))

    assert _cat(fake_server, path) == "a = 2"
    assert result.output.endswith(
        "@@ -1 +1 @@\n-a = 1\n\\ No newline at end of file\n+a = 2\n\\ No newline at end of file\n"
    )


async def test_a_new_file_gets_0644(executor, fake_server, folder):
    path = f"{folder}/new.txt"

    content = "hello\n"

    result = await _write(executor, fake_server, canonical(path, False, content=content))

    assert (result.error, result.exit_status) == (None, 0)
    assert _cat(fake_server, path) == content
    assert _stat(fake_server, path) == "megoo 644"
    assert result.output.startswith(f"--- /dev/null\n+++ b{path}\tsha256:{_sha(content)}\n")


async def test_a_symbolic_link_is_resolved_and_the_real_file_replaced(executor, fake_server, folder):
    real = f"{folder}/real.conf"
    _put(fake_server, real, TEXT, "0600")
    linked = fake_server.exec("ln", "-s", real, f"{folder}/link.conf", user="megoo")
    assert linked.returncode == 0, linked.stderr

    result = await _write(executor, fake_server, canonical(f"{folder}/link.conf", False, edits=[("2", "4")]))

    assert result.error is None
    assert fake_server.exec("readlink", f"{folder}/link.conf").stdout.strip() == real
    assert _cat(fake_server, real) == "listen = 80\nworkers = 4\n"
    assert _stat(fake_server, real) == "megoo 600"


@pytest.mark.parametrize(
    ("setup", "edits", "content", "reason"),
    [
        ("file", None, "x\n", "file_exists"),
        ("none", [("a", "b")], None, "file_not_found"),
        ("folder", [("a", "b")], None, "not_a_regular_file"),
        ("large", [("a", "b")], None, "too_large"),
        ("nul", [("a", "b")], None, "not_text"),
        ("file", [("absent", "b")], None, "edit_not_found"),
        ("file", [(" = ", "=")], None, "edit_ambiguous"),
    ],
)
async def test_a_refused_write_leaves_the_file_and_answers_why(
    executor, fake_server, folder, setup, edits, content, reason
):
    path = f"{folder}/target"
    if setup == "file":
        _put(fake_server, path, TEXT)
    elif setup == "folder":
        assert fake_server.exec("mkdir", path, user="megoo").returncode == 0
    elif setup == "large":
        _put(fake_server, path, "a" * (1_048_576 + 1))
    elif setup == "nul":
        assert fake_server.exec("sh", "-c", 'printf "a\\000b\\n" > "$1"', "sh", path, user="megoo").returncode == 0
    before = fake_server.exec("sh", "-c", 'sha256sum "$1" 2>&1; ls -A "$2"', "sh", path, folder).stdout

    result = await _write(executor, fake_server, canonical(path, False, edits=edits, content=content))

    assert (result.kind, result.error, result.exit_status, result.output) == ("file_write", reason, None, "")
    after = fake_server.exec("sh", "-c", 'sha256sum "$1" 2>&1; ls -A "$2"', "sh", path, folder).stdout
    assert after == before


async def test_a_file_changed_between_the_read_and_the_write_is_not_written(
    executor, fake_server, folder, monkeypatch
):
    path = f"{folder}/app.conf"
    _put(fake_server, path, TEXT)
    real_apply = files.apply

    def apply_while_someone_edits(text, edits):
        _put(fake_server, path, TEXT + "# someone\n")
        return real_apply(text, edits)

    monkeypatch.setattr(files, "apply", apply_while_someone_edits)

    result = await _write(executor, fake_server, canonical(path, False, edits=[("80", "81")]))

    assert (result.error, result.exit_status) == ("file_changed", None)
    assert _cat(fake_server, path) == TEXT + "# someone\n"
    assert fake_server.exec("sh", "-c", 'ls -A "$1"', "sh", folder).stdout.split() == ["app.conf"]


async def test_as_root_without_sudo_rights_is_permission_denied(executor, fake_server):
    path = "/etc/megoo-test.conf"
    _put(fake_server, path, TEXT, user=None)
    try:
        result = await _write(executor, fake_server, canonical(path, True, edits=[("80", "81")]))

        assert (result.error, result.exit_status) == ("permission_denied", None)
        assert _cat(fake_server, path) == TEXT
    finally:
        fake_server.exec("rm", "-f", path)


async def test_as_root_writes_as_the_command_account_and_keeps_roots_ownership(executor, fake_server):
    path = "/etc/megoo-test.conf"
    _put(fake_server, path, TEXT, mode="0640", user=None)
    try:
        target = await server(fake_server, f"files-{uuid4().hex[:8]}")
        settings = {"username": "megoo", "terminal_accounts": [], "vnc_port": None, "command_account": "megoo-run"}
        async with owner_session() as session:
            await session.execute(
                text("UPDATE servers SET connection_settings = CAST(:s AS jsonb) WHERE id = :id"),
                {"s": json.dumps(settings), "id": target.id},
            )
            await session.commit()
        command = canonical(path, True, edits=[("80", "81")])
        tool_call_id, approval_id = await approved(target.id, command, kind="file_write")

        result = await executor.execute(
            ask(target.id, command, tool_call_id=tool_call_id, approval_id=approval_id, kind="file_write")
        )

        assert (result.error, result.exit_status) == (None, 0)
        assert _cat(fake_server, path) == TEXT.replace("80", "81")
        assert _stat(fake_server, path) == "root 640"
    finally:
        fake_server.exec("rm", "-f", path)


async def test_a_file_megoo_may_not_write_is_permission_denied(executor, fake_server, folder):
    path = f"{folder}/locked.conf"
    _put(fake_server, path, TEXT)
    assert fake_server.exec("chmod", "0555", folder).returncode == 0
    try:
        result = await _write(executor, fake_server, canonical(path, False, edits=[("80", "81")]))
    finally:
        fake_server.exec("chmod", "0755", folder)

    assert (result.error, result.exit_status) == ("permission_denied", None)
    assert _cat(fake_server, path) == TEXT


SLOW_SHA256SUM = '#!/bin/sh\nsleep 1\nexec /usr/bin/sha256sum "$@"\n'


async def test_the_new_content_is_never_in_a_command_line(executor, fake_server, folder):
    path = f"{folder}/app.conf"
    _put(fake_server, path, TEXT)
    canary = "mita47-canary-" + os.urandom(8).hex()
    # A sha256sum that takes a second keeps the write's processes alive long enough to be seen.
    shim = fake_server.exec(
        "sh", "-c", 'cat > /usr/local/bin/sha256sum && chmod 0755 /usr/local/bin/sha256sum', input=SLOW_SHA256SUM
    )
    assert shim.returncode == 0, shim.stderr
    try:
        writing = asyncio.create_task(
            _write(executor, fake_server, canonical(path, False, edits=[("workers = 2", f"secret = {canary}")]))
        )
        polls: list[str] = []
        while not writing.done():
            listing = await asyncio.to_thread(fake_server.exec, "ps", "-eo", "args")
            cmdlines = await asyncio.to_thread(
                fake_server.exec, "sh", "-c", "cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' ' '"
            )
            polls += [listing.stdout, cmdlines.stdout]
            await asyncio.sleep(0.2)
        result = await writing
    finally:
        fake_server.exec("rm", "-f", "/usr/local/bin/sha256sum")

    assert result.error is None
    assert canary in _cat(fake_server, path)
    for poll in polls:
        assert canary not in poll
    assert any("megoo-write" in poll for poll in polls), "no poll saw the write run"
