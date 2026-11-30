"""GET /api/remote-sessions/{id}/files/check, /files/content and /files/text: a file leaves the server as a download or
into the editor, and each is a sftp.downloaded event with the hash of the bytes that were sent."""

import asyncio
import base64
import hashlib
from contextlib import AsyncExitStack

import httpx
import pytest
from auth_helpers import events
from files_helpers import container_sha256, files_terminal, files_url, scratch
from socket_helpers import serving

from app.auth.sessions import COOKIE
from app.core.config import get_settings
from app.main import create_app
from app.remote import live
from app.remote.files_router import DownloadCut
from app.ssh import client

SIZE = 300_000
BIG = 32 * 1024 * 1024  # more than the sockets hold, so a stream is still running when the test acts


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


def run(fake_server, script: str, *args: str) -> None:
    done = fake_server.exec("sh", "-c", script, "sh", *args, user="ops")
    assert done.returncode == 0, done.stderr


def random_file(fake_server, path: str, size: int) -> None:
    run(fake_server, 'head -c "$2" /dev/urandom > "$1"', path, str(size))


def container_bytes(fake_server, path: str) -> bytes:
    done = fake_server.exec("base64", "-w0", "--", path)
    assert done.returncode == 0, done.stderr
    return base64.b64decode(done.stdout)


async def get(terminal, suffix: str, path: str, **kwargs):
    browser, session_id = terminal
    return await browser.get(files_url(session_id, suffix), params={"path": path}, **kwargs)


async def downloaded(count: int = 1, timeout: float = 10) -> list:
    """The sftp.downloaded events, once there are `count` of them."""
    async with asyncio.timeout(timeout):
        while len(found := await events("sftp.downloaded")) < count:
            await asyncio.sleep(0.05)
    return found


def served(terminal, socket_base) -> httpx.AsyncClient:
    """A client of the app served on a real socket, as the terminal's browser, so a stream can be cut midway."""
    browser, _ = terminal
    return httpx.AsyncClient(
        base_url=f"http://{socket_base}", headers={"Cookie": f"{COOKIE}={browser.cookies.get(COOKIE)}"}, timeout=10
    )


async def drain(chunks) -> None:
    """Reads what is left of a stream that the server may cut."""
    try:
        async for _ in chunks:
            pass
    except httpx.TransportError:
        pass


async def test_check_answers_the_size_and_records_nothing_on_success(terminal, folder, fake_server):
    random_file(fake_server, f"{folder}/a.bin", 1234)

    answer = await get(terminal, "/check", f"{folder}/x/../a.bin")

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"path": f"{folder}/a.bin", "name": "a.bin", "size": 1234}
    assert await events("sftp.downloaded") == []


async def test_check_refuses_a_folder_409_is_a_directory_with_a_failed_event(terminal, folder):
    answer = await get(terminal, "/check", folder)

    assert (answer.status_code, answer.json()) == (409, {"detail": "is_a_directory"})
    (event,) = await events("sftp.downloaded")
    assert event.result == "failure"
    assert (event.result_detail["reason"], event.result_detail["path"]) == ("is_a_directory", folder)
    assert event.result_detail["sha256"] is None


async def test_a_download_sends_the_bytes_and_records_its_hash(terminal, folder, fake_server):
    _, session_id = terminal
    path = f"{folder}/rand om.bin"
    random_file(fake_server, path, SIZE)

    answer = await get(terminal, "/content", path)

    assert answer.status_code == 200, answer.text
    assert answer.content == container_bytes(fake_server, path)
    assert answer.headers["content-length"] == str(SIZE)
    assert answer.headers["content-disposition"] == "attachment; filename*=UTF-8''rand%20om.bin"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["x-content-type-options"] == "nosniff"
    (event,) = await events("sftp.downloaded")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["path"], detail["kind"], detail["size"], detail["account"]) == (path, "file", SIZE, "ops")
    assert detail["sha256"] == container_sha256(fake_server, path) == hashlib.sha256(answer.content).hexdigest()
    assert event.context["remote_session"] == str(session_id)


async def test_a_download_follows_a_link(terminal, folder, fake_server):
    random_file(fake_server, f"{folder}/real.bin", 1000)
    run(fake_server, 'ln -s real.bin "$1/link"', folder)

    answer = await get(terminal, "/content", f"{folder}/link")

    assert answer.status_code == 200, answer.text
    assert len(answer.content) == 1000
    (event,) = await events("sftp.downloaded")
    assert (event.result_detail["path"], event.result_detail["kind"]) == (f"{folder}/link", "file")


async def test_a_cross_site_download_is_403(terminal, folder, fake_server):
    random_file(fake_server, f"{folder}/a.bin", 10)
    path = f"{folder}/a.bin"

    cross = await get(terminal, "/content", path, headers={"Sec-Fetch-Site": "cross-site"})
    same = await get(terminal, "/content", path, headers={"Sec-Fetch-Site": "same-origin"})
    absent = await get(terminal, "/content", path)

    assert (cross.status_code, cross.json()) == (403, {"detail": "cross_site"})
    assert (same.status_code, absent.status_code) == (200, 200)
    refused, *rest = await events("sftp.downloaded")
    assert (refused.result, refused.result_detail["reason"]) == ("failure", "cross_site")
    assert [event.result for event in rest] == ["success", "success"]


async def test_a_cut_download_is_a_failure_with_bytes_sent(terminal, folder, fake_server, socket_base):
    _, session_id = terminal
    random_file(fake_server, f"{folder}/big.bin", BIG)

    async with served(terminal, socket_base) as browser:
        async with browser.stream("GET", files_url(session_id, "/content"), params={"path": f"{folder}/big.bin"}) as r:
            assert r.status_code == 200
            await anext(r.aiter_raw())

    (event,) = await downloaded()
    assert (event.result, event.result_detail["reason"]) == ("failure", "cancelled")
    assert 0 < event.result_detail["bytes_sent"] < BIG
    assert event.result_detail["sha256"] is None
    async with asyncio.timeout(5):
        while live.get(session_id).transfers_running():
            await asyncio.sleep(0.05)


async def test_a_file_that_shrinks_ends_early_as_a_failure(terminal, folder, fake_server, monkeypatch):
    random_file(fake_server, f"{folder}/a.bin", SIZE)
    read = client.SftpReader.read
    calls = 0

    async def shrinking(self, size=client.SFTP_CHUNK):
        nonlocal calls
        calls += 1
        return await read(self, size) if calls == 1 else b""

    monkeypatch.setattr(client.SftpReader, "read", shrinking)

    with pytest.raises(DownloadCut):
        await get(terminal, "/content", f"{folder}/a.bin")

    (event,) = await events("sftp.downloaded")
    assert (event.result, event.result_detail["reason"]) == ("failure", "shorter")
    assert event.result_detail["size"] == SIZE
    assert event.result_detail["bytes_sent"] < SIZE


async def test_permission_denied_is_a_failed_event(terminal):
    check = await get(terminal, "/check", "/etc/shadow")
    content = await get(terminal, "/content", "/etc/shadow")

    assert (check.status_code, check.json()) == (403, {"detail": "permission_denied"})
    assert (content.status_code, content.json()) == (403, {"detail": "permission_denied"})
    found = await events("sftp.downloaded")
    assert [(event.result, event.result_detail["reason"]) for event in found] == [("failure", "permission_denied")] * 2


async def test_a_file_over_the_limit_is_413_too_large(terminal, folder, fake_server, monkeypatch):
    monkeypatch.setattr(get_settings(), "file_transfer_max_mb", 1)
    random_file(fake_server, f"{folder}/a.bin", 1024 * 1024 + 1)

    check = await get(terminal, "/check", f"{folder}/a.bin")
    content = await get(terminal, "/content", f"{folder}/a.bin")

    assert (check.status_code, check.json()) == (413, {"detail": "too_large"})
    assert (content.status_code, content.json()) == (413, {"detail": "too_large"})
    found = await events("sftp.downloaded")
    assert [(event.result_detail["reason"], event.result_detail["size"]) for event in found] == [
        ("too_large", 1024 * 1024 + 1)
    ] * 2


async def test_a_fourth_transfer_is_429(terminal, folder, fake_server):
    _, session_id = terminal
    random_file(fake_server, f"{folder}/a.bin", 10)
    session_files = live.get(session_id).files

    async with AsyncExitStack() as held:
        for _ in range(3):
            await held.enter_async_context(session_files.transfer())
        answer = await get(terminal, "/content", f"{folder}/a.bin")

    assert (answer.status_code, answer.json()) == (429, {"detail": "too_many_transfers"})
    (event,) = await events("sftp.downloaded")
    assert (event.result, event.result_detail["reason"]) == ("failure", "too_many_transfers")
    assert session_files.running == 0


async def test_the_check_refuses_429_when_no_transfer_slot_is_free(terminal, folder, fake_server):
    _, session_id = terminal
    random_file(fake_server, f"{folder}/a.bin", 10)
    session_files = live.get(session_id).files

    async with AsyncExitStack() as held:
        for _ in range(3):
            await held.enter_async_context(session_files.transfer())
        answer = await get(terminal, "/check", f"{folder}/a.bin")

    assert (answer.status_code, answer.json()) == (429, {"detail": "too_many_transfers"})
    (event,) = await events("sftp.downloaded")
    assert (event.result, event.result_detail["reason"]) == ("failure", "too_many_transfers")
    assert session_files.running == 0


async def test_the_editor_reads_text_and_it_is_a_download_via_editor(terminal, folder, fake_server):
    path = f"{folder}/notes.txt"
    run(fake_server, 'printf "h\\303\\251llo\\r\\nworld\\r\\n" > "$1" && touch -d @1700000000 "$1"', path)

    answer = await get(terminal, "/text", path)

    assert answer.status_code == 200, answer.text
    sha256 = container_sha256(fake_server, path)
    assert answer.json() == {
        "path": path,
        "content": "héllo\r\nworld\r\n",
        "size": 15,
        "sha256": sha256,
        "modified": "2023-11-14T22:13:20Z",
    }
    (event,) = await events("sftp.downloaded")
    assert event.result == "success"
    detail = event.result_detail
    assert (detail["via"], detail["path"], detail["kind"], detail["size"], detail["sha256"]) == (
        "editor", path, "file", 15, sha256
    )
    assert "content" not in detail


async def test_the_editor_refuses_over_1_mib_413_too_large_and_binary_415_not_text(terminal, folder, fake_server):
    run(fake_server, 'head -c 1048577 /dev/zero | tr "\\0" a > "$1/big.txt"', folder)
    run(fake_server, 'printf "a\\000b" > "$1/bin"', folder)

    big = await get(terminal, "/text", f"{folder}/big.txt")
    binary = await get(terminal, "/text", f"{folder}/bin")

    assert (big.status_code, big.json()) == (413, {"detail": "too_large"})
    assert (binary.status_code, binary.json()) == (415, {"detail": "not_text"})
    found = await events("sftp.downloaded")
    assert [(event.result, event.result_detail["reason"], event.result_detail["via"]) for event in found] == [
        ("failure", "too_large", "editor"),
        ("failure", "not_text", "editor"),
    ]
    assert [event.result_detail["sha256"] for event in found] == [None, None]


async def test_a_session_ending_mid_download_is_session_ended(terminal, folder, fake_server, socket_base):
    _, session_id = terminal
    random_file(fake_server, f"{folder}/big.bin", BIG)

    async with served(terminal, socket_base) as browser:
        async with browser.stream("GET", files_url(session_id, "/content"), params={"path": f"{folder}/big.bin"}) as r:
            assert r.status_code == 200
            chunks = r.aiter_raw()
            await anext(chunks)
            live.get(session_id).request_end("x", None)
            await drain(chunks)

    (event,) = await downloaded()
    assert (event.result, event.result_detail["reason"]) == ("failure", "session_ended")
    assert 0 < event.result_detail["bytes_sent"] < BIG
