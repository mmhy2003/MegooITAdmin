"""PUT /api/remote-sessions/{id}/files/content: an upload is written to a part file beside its target and takes the
target's name only when complete, never replacing a file unasked. Each is a sftp.uploaded event with the hash of the
bytes received."""

import asyncio
import hashlib
import os
from contextlib import AsyncExitStack

import httpx
import pytest
from auth_helpers import events
from files_helpers import container_sha256, files_terminal, files_url, scratch
from socket_helpers import serving

from app.auth.sessions import COOKIE
from app.main import create_app
from app.remote import files_router, live

SIZE = 200_000


@pytest.fixture
async def socket_base(api):
    async with serving(create_app()) as base:
        yield base


@pytest.fixture
async def terminal(api, clock, socket_base, fake_server):
    async with files_terminal(api, clock, socket_base, fake_server) as (_, browser, _, session_id, _):
        yield browser, session_id


@pytest.fixture
def folder(fake_server):
    with scratch(fake_server) as made:
        yield made


def run(fake_server, script: str, *args: str) -> str:
    done = fake_server.exec("sh", "-c", script, "sh", *args, user="ops")
    assert done.returncode == 0, done.stderr
    return done.stdout


def names(fake_server, folder: str) -> list[str]:
    return sorted(run(fake_server, 'ls -a "$1"', folder).split())


async def put(terminal, path: str, content, **params):
    browser, session_id = terminal
    return await browser.put(files_url(session_id, "/content"), params={"path": path, **params}, content=content)


async def uploaded(timeout: float = 10) -> list:
    """The sftp.uploaded events, once there is one."""
    async with asyncio.timeout(timeout):
        while not (found := await events("sftp.uploaded")):
            await asyncio.sleep(0.05)
    return found


def failures(found) -> list[tuple[str, str]]:
    return [(event.result, event.result_detail["reason"]) for event in found]


async def test_an_upload_lands_under_its_name_and_records_its_hash(terminal, folder, fake_server):
    _, session_id = terminal
    data = os.urandom(SIZE)
    path = f"{folder}/new.bin"

    answer = await put(terminal, f"{folder}/x/../new.bin", data)

    assert answer.status_code == 200, answer.text
    sha256 = hashlib.sha256(data).hexdigest()
    assert answer.json() == {"path": path, "size": SIZE, "sha256": sha256}
    assert container_sha256(fake_server, path) == sha256
    (event,) = await events("sftp.uploaded")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["kind"], detail["size"], detail["sha256"]) == (path, "file", SIZE, sha256)
    assert detail["account"] == "ops"
    assert "replaced" not in detail
    assert event.context["remote_session"] == str(session_id)
    assert names(fake_server, folder) == [".", "..", "new.bin"]


async def test_an_existing_name_is_409_exists_without_replace(terminal, folder, fake_server):
    run(fake_server, 'printf old > "$1/a.txt"', folder)
    before = container_sha256(fake_server, f"{folder}/a.txt")

    answer = await put(terminal, f"{folder}/a.txt", b"new")

    assert (answer.status_code, answer.json()) == (409, {"detail": "exists"})
    assert failures(await events("sftp.uploaded")) == [("failure", "exists")]
    assert container_sha256(fake_server, f"{folder}/a.txt") == before
    assert names(fake_server, folder) == [".", "..", "a.txt"]


async def test_replace_keeps_the_mode_and_records_the_replaced_file(terminal, folder, fake_server):
    path = f"{folder}/a.txt"
    run(fake_server, 'printf "old content" > "$1" && chmod 640 "$1"', path)
    old_sha256 = container_sha256(fake_server, path)

    answer = await put(terminal, path, b"new content!", replace="true")

    assert answer.status_code == 200, answer.text
    assert run(fake_server, 'cat "$1"', path) == "new content!"
    assert run(fake_server, 'stat -c %a "$1"', path).strip() == "640"
    (event,) = await events("sftp.uploaded")
    assert event.result == "success"
    assert event.result_detail["replaced"] == {"size": 11, "sha256": old_sha256}
    assert event.result_detail["sha256"] == hashlib.sha256(b"new content!").hexdigest()
    assert names(fake_server, folder) == [".", "..", "a.txt"]


async def test_a_folder_at_the_target_is_409_is_a_directory(terminal, folder, fake_server):
    run(fake_server, 'mkdir "$1/sub"', folder)

    answer = await put(terminal, f"{folder}/sub", b"x", replace="true")

    assert (answer.status_code, answer.json()) == (409, {"detail": "is_a_directory"})
    assert failures(await events("sftp.uploaded")) == [("failure", "is_a_directory")]


async def test_a_body_over_the_limit_is_413_and_leaves_nothing(terminal, folder, fake_server, monkeypatch):
    monkeypatch.setattr(files_router, "_max_bytes", lambda: 1000)

    async def chunked():
        for _ in range(4):
            yield b"x" * 400

    declared = await put(terminal, f"{folder}/a.bin", b"x" * 1001)
    streamed = await put(terminal, f"{folder}/b.bin", chunked())

    assert (declared.status_code, declared.json()) == (413, {"detail": "too_large"})
    assert (streamed.status_code, streamed.json()) == (413, {"detail": "too_large"})
    assert failures(await events("sftp.uploaded")) == [("failure", "too_large")] * 2
    assert names(fake_server, folder) == [".", ".."]


async def test_a_cancelled_upload_leaves_no_part_and_a_failed_event(terminal, folder, fake_server, socket_base):
    browser, session_id = terminal

    async def broken():
        yield b"x" * 65536
        await asyncio.sleep(0.5)
        raise RuntimeError("the browser left")

    async with httpx.AsyncClient(
        base_url=f"http://{socket_base}", headers={"Cookie": f"{COOKIE}={browser.cookies.get(COOKIE)}"}, timeout=10
    ) as served:
        with pytest.raises(RuntimeError):
            await served.put(files_url(session_id, "/content"), params={"path": f"{folder}/a.bin"}, content=broken())

    (event,) = await uploaded()
    assert (event.result, event.result_detail["reason"]) == ("failure", "cancelled")
    assert event.result_detail["sha256"] is None
    async with asyncio.timeout(5):
        while names(fake_server, folder) != [".", ".."]:
            await asyncio.sleep(0.05)
    assert live.get(session_id).transfers_running() == 0


async def test_permission_denied_in_a_folder_of_root_is_a_failed_event(terminal):
    answer = await put(terminal, "/etc/x", b"x")

    assert (answer.status_code, answer.json()) == (403, {"detail": "permission_denied"})
    (event,) = await events("sftp.uploaded")
    assert (event.result, event.result_detail["reason"], event.result_detail["path"]) == (
        "failure", "permission_denied", "/etc/x"
    )


async def test_a_fourth_transfer_is_429(terminal, folder, fake_server):
    _, session_id = terminal
    session_files = live.get(session_id).files

    async with AsyncExitStack() as held:
        for _ in range(3):
            await held.enter_async_context(session_files.transfer())
        answer = await put(terminal, f"{folder}/a.bin", b"x")

    assert (answer.status_code, answer.json()) == (429, {"detail": "too_many_transfers"})
    assert failures(await events("sftp.uploaded")) == [("failure", "too_many_transfers")]
    assert names(fake_server, folder) == [".", ".."]
    assert session_files.running == 0


async def test_an_upload_moves_the_idle_clock(terminal, folder):
    _, session_id = terminal
    live_session = live.get(session_id)
    before = live_session.last_active

    assert (await put(terminal, f"{folder}/a.bin", b"x")).status_code == 200
    assert live_session.last_active > before


async def test_a_slow_upload_does_not_hold_up_the_same_sign_in(terminal, folder, clock, socket_base):
    """An upload that moves the sign-in's last_seen_at must not keep that row locked while its body streams in."""
    browser, session_id = terminal
    clock.advance(minutes=2)
    listed = asyncio.Event()

    async def slow():
        yield b"x" * 65536
        async with asyncio.timeout(10):
            await listed.wait()
        yield b"y"

    async with httpx.AsyncClient(
        base_url=f"http://{socket_base}", headers={"Cookie": f"{COOKIE}={browser.cookies.get(COOKIE)}"}, timeout=15
    ) as served:
        uploading = asyncio.create_task(
            served.put(files_url(session_id, "/content"), params={"path": f"{folder}/a.bin"}, content=slow())
        )
        try:
            async with asyncio.timeout(10):
                while live.get(session_id).transfers_running() == 0:
                    await asyncio.sleep(0.05)
            clock.advance(minutes=2)
            async with asyncio.timeout(5):
                answer = await served.get(files_url(session_id), params={"path": folder})
            assert answer.status_code == 200, answer.text
        finally:
            listed.set()
        assert (await uploading).status_code == 200
