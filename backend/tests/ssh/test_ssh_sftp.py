import hashlib
import os
import uuid
from dataclasses import dataclass

import pytest

from app.ssh.client import FileRefused, Sftp, SftpUnavailable, connect, file_sha256, sftp


@dataclass
class Here:
    """An SFTP client signed in as ops, and a fresh folder of ops's to work in."""

    s: Sftp
    conn: object
    folder: str
    server: object

    def sh(self, script: str) -> str:
        """Runs the script as ops in the folder, and returns its output."""
        result = self.server.exec("sh", "-c", f'cd "$1" && {script}', "sh", self.folder, user="ops")
        assert result.returncode == 0, result.stderr
        return result.stdout


@pytest.fixture
async def here(fake_server):
    folder = f"/home/ops/t-{uuid.uuid4().hex}"
    made = fake_server.exec("mkdir", folder, user="ops")
    assert made.returncode == 0, made.stderr
    try:
        async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
            s = await sftp(conn)
            try:
                yield Here(s=s, conn=conn, folder=folder, server=fake_server)
            finally:
                await s.close()
    finally:
        fake_server.exec("rm", "-rf", folder)


async def read_all(s: Sftp, path: str) -> bytes:
    data = b""
    async with s.reader(path) as reader:
        while chunk := await reader.read():
            data += chunk
    return data


async def test_home_is_the_accounts_home_folder(here):
    assert await here.s.home() == "/home/ops"


async def test_a_listing_holds_files_folders_and_a_link_with_its_target(here):
    here.sh("printf abc > a.txt && chmod 0640 a.txt && mkdir d && ln -s a.txt l")

    entries, truncated = await here.s.list(here.folder, 100)

    assert not truncated
    by_name = {entry.name: entry for entry in entries}
    assert set(by_name) == {b"a.txt", b"d", b"l"}
    assert by_name[b"a.txt"].stat.kind == "file"
    assert by_name[b"a.txt"].stat.size == 3
    assert by_name[b"a.txt"].stat.mode == 0o640
    assert by_name[b"a.txt"].stat.modified is not None
    assert by_name[b"a.txt"].link_target is None
    assert by_name[b"d"].stat.kind == "folder"
    assert by_name[b"l"].stat.kind == "link"
    assert by_name[b"l"].link_target == b"a.txt"


async def test_a_listing_stops_at_its_limit(here):
    here.sh("touch one two three")

    entries, truncated = await here.s.list(here.folder, 2)

    assert len(entries) == 2
    assert truncated


async def test_a_name_that_is_not_utf8_is_listed_as_bytes(here):
    here.sh("touch \"$(printf 'x\\377')\"")

    entries, _ = await here.s.list(here.folder, 100)

    assert [entry.name for entry in entries] == [b"x\xff"]


async def test_read_and_write_in_pieces(here):
    data = os.urandom(200_000)
    path = f"{here.folder}/big.bin"

    async with here.s.writer(path, exclusive=True) as writer:
        for start in range(0, len(data), 70_000):
            await writer.write(data[start : start + 70_000])

    assert await read_all(here.s, path) == data
    assert here.sh("sha256sum big.bin").split()[0] == hashlib.sha256(data).hexdigest()


async def test_an_exclusive_writer_refuses_an_existing_file(here):
    here.sh("printf old > a.txt")

    with pytest.raises(FileRefused) as refused:
        async with here.s.writer(f"{here.folder}/a.txt", exclusive=True) as writer:
            await writer.write(b"new")

    assert refused.value.reason == "exists"
    assert here.sh("cat a.txt") == "old"


async def test_writing_in_place_keeps_the_mode(here):
    here.sh("printf old > a.txt && chmod 0600 a.txt")

    async with here.s.writer(f"{here.folder}/a.txt", exclusive=False) as writer:
        await writer.write(b"new")

    assert here.sh("cat a.txt") == "new"
    assert here.sh("stat -c %a a.txt").strip() == "600"


async def test_rename_refuses_an_existing_target_and_replace_replaces_it(here):
    here.sh("printf a > a.txt && printf b > b.txt")

    with pytest.raises(FileRefused) as refused:
        await here.s.rename(f"{here.folder}/a.txt", f"{here.folder}/b.txt")
    assert refused.value.reason == "exists"
    assert here.sh("cat b.txt") == "b"

    await here.s.rename(f"{here.folder}/a.txt", f"{here.folder}/c.txt")
    assert here.sh("ls") == "b.txt\nc.txt\n"

    await here.s.replace(f"{here.folder}/c.txt", f"{here.folder}/b.txt")
    assert here.sh("ls") == "b.txt\n"
    assert here.sh("cat b.txt") == "a"


async def test_remove_rmdir_and_a_full_folder(here):
    here.sh("touch a.txt && mkdir empty full && touch full/x")

    await here.s.remove(f"{here.folder}/a.txt")
    await here.s.rmdir(f"{here.folder}/empty")
    with pytest.raises(FileRefused) as refused:
        await here.s.rmdir(f"{here.folder}/full")

    assert refused.value.reason == "not_empty"
    assert here.sh("ls") == "full\n"


async def test_chmod_sets_the_mode(here):
    here.sh("touch a.txt && chmod 0644 a.txt")

    await here.s.chmod(f"{here.folder}/a.txt", 0o600)

    assert (await here.s.stat(f"{here.folder}/a.txt")).mode == 0o600


async def test_stat_follows_a_link_and_lstat_does_not(here):
    here.sh("printf abc > a.txt && ln -s a.txt l")

    assert (await here.s.stat(f"{here.folder}/l")).kind == "file"
    assert (await here.s.lstat(f"{here.folder}/l")).kind == "link"


async def test_readlink_gives_a_links_target_and_none_for_anything_else(here):
    here.sh("printf abc > a.txt && ln -s a.txt l && ln -s gone broken")

    assert await here.s.readlink(f"{here.folder}/l") == "a.txt"
    assert await here.s.readlink(f"{here.folder}/broken") == "gone"
    assert await here.s.readlink(f"{here.folder}/a.txt") is None
    assert await here.s.readlink(f"{here.folder}/missing") is None


async def test_each_refusal_has_its_reason(here):
    here.sh("touch a.txt && mkdir d")

    async def reason(action) -> str:
        with pytest.raises(FileRefused) as refused:
            await action()
        return refused.value.reason

    assert await reason(lambda: here.s.stat(f"{here.folder}/missing")) == "no_such_file"
    assert await reason(lambda: read_all(here.s, "/etc/shadow")) == "permission_denied"
    assert await reason(lambda: read_all(here.s, f"{here.folder}/d")) == "is_a_directory"
    assert await reason(lambda: here.s.list(f"{here.folder}/a.txt", 100)) == "not_a_folder"


async def test_file_sha256_matches_the_container(here):
    here.sh("printf abc > a.txt && printf def > 'back\\slash'")

    assert await file_sha256(here.conn, f"{here.folder}/a.txt") == hashlib.sha256(b"abc").hexdigest()
    # sha256sum starts the line of a name with a backslash with "\".
    assert await file_sha256(here.conn, f"{here.folder}/back\\slash") == hashlib.sha256(b"def").hexdigest()


async def test_file_sha256_is_none_without_the_tool(here):
    here.sh("printf abc > a.txt")

    with here.server.hidden("/usr/bin/sha256sum"):
        assert await file_sha256(here.conn, f"{here.folder}/a.txt") is None


async def test_file_sha256_is_none_for_a_path_a_command_cannot_carry(here):
    assert await file_sha256(here.conn, f"{here.folder}/new\nline") is None


async def test_file_sha256_is_none_for_a_missing_file(here):
    assert await file_sha256(here.conn, f"{here.folder}/missing") is None


async def test_a_server_without_sftp_is_sftp_unavailable(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        with fake_server.hidden("/usr/lib/openssh/sftp-server"):
            with pytest.raises(SftpUnavailable):
                await sftp(conn)
