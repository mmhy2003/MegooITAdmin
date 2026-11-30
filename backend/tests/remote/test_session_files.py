import uuid
from contextlib import AsyncExitStack

import pytest

from app.remote.files import MAX_TRANSFERS, HashFailed, SessionEnded, SessionFiles, TooManyTransfers
from app.ssh.client import connect


@pytest.fixture
async def files(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        files = SessionFiles(conn)
        try:
            yield files
        finally:
            await files.close()


@pytest.fixture
def folder(fake_server):
    folder = f"/home/ops/t-{uuid.uuid4().hex}"
    made = fake_server.exec("mkdir", folder, user="ops")
    assert made.returncode == 0, made.stderr
    yield folder
    fake_server.exec("rm", "-rf", folder)


async def test_sftp_starts_once(files):
    assert not files.started
    first = await files.sftp()

    assert await files.sftp() is first
    assert files.started


async def test_a_fourth_transfer_is_refused(files):
    async with AsyncExitStack() as stack:
        for _ in range(MAX_TRANSFERS):
            await stack.enter_async_context(files.transfer())
        assert files.running == 3

        with pytest.raises(TooManyTransfers):
            async with files.transfer():
                pass
        assert files.running == 3

    assert files.running == 0
    async with files.transfer():
        assert files.running == 1


async def test_sha256_of_uses_the_server_and_falls_back(files, folder, fake_server):
    path = f"{folder}/a.bin"
    written = fake_server.exec("sh", "-c", 'head -c 200000 /dev/urandom > "$1"', "sh", path, user="ops")
    assert written.returncode == 0, written.stderr
    expected = fake_server.exec("sha256sum", path).stdout.split()[0]

    assert await files.sha256_of(path) == expected
    with fake_server.hidden("/usr/bin/sha256sum"):
        assert await files.sha256_of(path) == expected


async def test_sha256_of_an_unreadable_file_is_hash_failed(files):
    with pytest.raises(HashFailed):
        await files.sha256_of("/etc/shadow")


async def test_after_close_sftp_raises_session_ended(files):
    await files.sftp()

    await files.close()
    await files.close()

    assert files.closed
    with pytest.raises(SessionEnded):
        await files.sftp()
    with pytest.raises(SessionEnded):
        await files.sha256_of("/etc/hostname")
