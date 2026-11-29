import asyncio

import asyncssh
import pytest
from collector_helpers import eventually

from app.ssh import client
from app.ssh.client import Unreachable, connect, shell


async def read_until(sh: client.Shell, mark: bytes, timeout: float = 5.0) -> bytes:
    """What the shell printed up to and including `mark`."""
    seen = b""
    async with asyncio.timeout(timeout):
        while mark not in seen:
            chunk = await sh.read()
            assert chunk, f"the shell ended before {mark!r}: {seen!r}"
            seen += chunk
    return seen


async def test_an_echo_comes_back(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        async with shell(conn, 80, 24) as sh:
            await sh.write(b"echo mark-$((40+2))\n")
            await read_until(sh, b"mark-42")


async def test_a_resize_reaches_the_terminal(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        async with shell(conn, 80, 24) as sh:
            sh.resize(120, 40)
            await sh.write(b"stty size\n")
            await read_until(sh, b"40 120")


async def test_exit_ends_the_output_with_its_status(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        async with shell(conn, 80, 24) as sh:
            await sh.write(b"exit 3\n")
            async with asyncio.timeout(5):
                while await sh.read():
                    pass
            assert await sh.read() == b""
            assert await sh.exit_status() == 3


async def test_leaving_leaves_no_process(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        async with shell(conn, 80, 24) as sh:
            await sh.write(b"sleep 300; echo never\n")
            await eventually(lambda: fake_server.processes("ops") >= 2, timeout=5)

    await eventually(lambda: fake_server.processes("ops") == 0)


@pytest.mark.parametrize("cols, rows", [(0, 24), (80, 0), (1001, 24), (80, 1001)])
async def test_a_shell_refuses_a_size_out_of_range(fake_server, cols, rows):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        with pytest.raises(ValueError):
            async with shell(conn, cols, rows):
                pass


async def test_a_resize_refuses_a_size_out_of_range(fake_server):
    async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()) as conn:
        async with shell(conn, 80, 24) as sh:
            with pytest.raises(ValueError):
                sh.resize(1001, 1)
            with pytest.raises(ValueError):
                sh.resize(80, 0)


async def test_keepalive_is_passed_to_asyncssh(fake_server, monkeypatch):
    seen: dict = {}

    async def recorder(*args, **kwargs):
        seen.update(kwargs)
        raise OSError("no route")

    monkeypatch.setattr(asyncssh, "connect", recorder)
    with pytest.raises(Unreachable):
        async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key(), keepalive=30):
            pass

    assert seen["keepalive_interval"] == 30
    assert seen["keepalive_count_max"] == client.KEEPALIVE_COUNT == 3


async def test_no_keepalive_by_default(fake_server, monkeypatch):
    seen: dict = {}

    async def recorder(*args, **kwargs):
        seen.update(kwargs)
        raise OSError("no route")

    monkeypatch.setattr(asyncssh, "connect", recorder)
    with pytest.raises(Unreachable):
        async with connect(fake_server.host, fake_server.port, "ops", fake_server.host_key()):
            pass

    assert seen["keepalive_interval"] == 0
