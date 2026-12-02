"""guacd's handshake against the real guacd of the test set and the fake desktop, with parameters built by hand.

These also prove what the rest of the desktop work stands on: guacd signs in to an RDP server with NLA and refuses a
certificate other than the pinned one, it runs under the backend's user id, and its statuses are the ones guac.py's
docstring maps.
"""

import asyncio
import socket
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fake_desktop import PASSWORD, USER, VNC_PASSWORD, FakeDesktop, container_of

from app.desktop.guac import (
    GuacdClosed,
    GuacdConnection,
    GuacdError,
    GuacdUnavailable,
    Instruction,
    Parser,
    ScreenSize,
    encode,
    join_connection,
    open_connection,
)

SIZE = ScreenSize(width=1024, height=768, dpi=96)
FIRST_FRAME = 30.0
DRAWING = {"img", "rect", "copy", "cfill", "size", "cursor", "blob"}


def rdp_params(desktop: FakeDesktop, *, fingerprint: str | None = None, password: str = PASSWORD) -> dict[str, str]:
    return {
        "hostname": desktop.host,
        "port": str(desktop.rdp_port),
        "username": USER,
        "password": password,
        "security": "nla",
        "ignore-cert": "false",
        "cert-fingerprints": fingerprint or desktop.fingerprint(),
        "disable-audio": "true",
    }


def vnc_params(desktop: FakeDesktop, *, password: str = VNC_PASSWORD) -> dict[str, str]:
    return {"hostname": desktop.host, "port": str(desktop.vnc_port), "password": password}


async def first_of(connection: GuacdConnection, opcodes: set[str], timeout: float = FIRST_FRAME) -> Instruction:
    """The first instruction among these opcodes, or an error or disconnect, whichever guacd sends first. Each sync on
    the way is answered, as a browser does."""
    async with asyncio.timeout(timeout):
        while True:
            instruction, _ = await connection.read()
            if instruction.opcode == "sync":
                await connection.write(encode("sync", instruction.args[0]))
            if instruction.opcode in opcodes | {"error", "disconnect"}:
                return instruction


@asynccontextmanager
async def kept_alive(connection: GuacdConnection) -> AsyncIterator[None]:
    """While the block runs, the connection answers every sync and sends a nop every 2 seconds, as a browser does.
    guacd drops a user that sent nothing for 15 seconds, and ends the connection when it drops the owner."""

    async def answer() -> None:
        while True:
            instruction, _ = await connection.read()
            if instruction.opcode == "sync":
                await connection.write(encode("sync", instruction.args[0]))

    tasks = [asyncio.create_task(answer()), asyncio.create_task(ping(connection))]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def ping(connection: GuacdConnection) -> None:
    while True:
        await connection.write(encode("nop"))
        await asyncio.sleep(2)


@asynccontextmanager
async def pinged(connection: GuacdConnection) -> AsyncIterator[None]:
    """While the block runs, the connection sends a nop every 2 seconds and reads nothing. A joining user gets the
    screen only between two frames, which a busy screen can hold back past the 15 seconds after which guacd drops a
    user that sent nothing."""
    task = asyncio.create_task(ping(connection))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def first_frame(connection: GuacdConnection) -> Instruction:
    """The sync that ends the first frame showing the remote screen. guacd sends a sync of its own before the remote
    connection is up, so a frame is an img, then a sync."""
    await first_of(connection, {"img"})
    return await first_of(connection, {"sync"})


async def ends_with(connection: GuacdConnection) -> Instruction | None:
    """How a connection that must fail ends: its error or disconnect instruction, or None when guacd just closed.
    An image of the remote screen before that is a failure of the test."""
    try:
        instruction = await first_of(connection, {"img"})
    except GuacdClosed:
        return None
    assert instruction.opcode != "img", "guacd drew the screen of a connection that must fail"
    return instruction


async def open_rdp(desktop: FakeDesktop, **kwargs) -> GuacdConnection:
    return await open_connection("rdp", rdp_params(desktop, **kwargs), SIZE, host="127.0.0.1", port=desktop.guacd_port)


async def open_vnc(desktop: FakeDesktop, **kwargs) -> GuacdConnection:
    return await open_connection("vnc", vnc_params(desktop, **kwargs), SIZE, host="127.0.0.1", port=desktop.guacd_port)


async def test_rdp_with_nla_and_the_pinned_fingerprint_draws_a_frame(fake_desktop: FakeDesktop):
    connection = await open_rdp(fake_desktop)
    try:
        assert connection.connection_id.startswith("$")
        assert (await first_frame(connection)).opcode == "sync"
    finally:
        await connection.close()


async def test_rdp_with_another_fingerprint_is_refused(fake_desktop: FakeDesktop):
    pinned = fake_desktop.fingerprint()
    fake_desktop.swap_certificate()
    assert fake_desktop.fingerprint() != pinned
    connection = await open_rdp(fake_desktop, fingerprint=pinned)
    try:
        ended = await ends_with(connection)
    finally:
        await connection.close()
    # guacd says "SSL/TLS connection failed (untrusted/self-signed certificate?)" with UPSTREAM_NOT_FOUND.
    assert ended is not None and ended.opcode == "error"
    assert int(ended.args[1]) == 0x0207


async def test_rdp_with_a_wrong_password_is_refused(fake_desktop: FakeDesktop):
    connection = await open_rdp(fake_desktop, password="not-the-password")
    try:
        ended = await ends_with(connection)
    finally:
        await connection.close()
    # "Authentication failure (invalid credentials?)", CLIENT_UNAUTHORIZED.
    assert ended is not None and ended.opcode == "error"
    assert int(ended.args[1]) == 0x0301


async def test_vnc_with_its_password_draws_a_frame(fake_desktop: FakeDesktop):
    connection = await open_vnc(fake_desktop)
    try:
        assert (await first_frame(connection)).opcode == "sync"
    finally:
        await connection.close()


async def test_vnc_with_a_wrong_password_is_refused(fake_desktop: FakeDesktop):
    connection = await open_vnc(fake_desktop, password="wrong")
    try:
        ended = await ends_with(connection)
    finally:
        await connection.close()
    # guacd's VNC client does not tell a refused password from an unreachable server: "Aborted. See logs.",
    # UPSTREAM_NOT_FOUND.
    assert ended is not None and ended.opcode == "error"
    assert int(ended.args[1]) == 0x0207


async def test_a_read_only_join_receives_the_drawing(fake_desktop: FakeDesktop):
    connection = await open_rdp(fake_desktop)
    try:
        await first_frame(connection)
        async with kept_alive(connection):
            watcher = await join_connection(connection.connection_id, SIZE, host="127.0.0.1",
                                            port=fake_desktop.guacd_port)
            try:
                assert watcher.connection_id == connection.connection_id
                # An error or a disconnect carries guacd's status and message, which the failure shows.
                async with pinged(watcher):
                    drawing = await first_of(watcher, DRAWING)
                    assert drawing.opcode in DRAWING, drawing
                    sync = await first_of(watcher, {"sync"})
                    assert sync.opcode == "sync", sync
            finally:
                await watcher.close()
    finally:
        await connection.close()


async def test_joining_an_unknown_connection_is_an_error(fake_desktop: FakeDesktop):
    with pytest.raises((GuacdError, GuacdClosed)):
        await join_connection("$00000000-0000-0000-0000-000000000000", SIZE, host="127.0.0.1",
                              port=fake_desktop.guacd_port)


async def test_guacd_down_is_unavailable():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    with pytest.raises(GuacdUnavailable):
        await open_connection("vnc", {}, SIZE, host="127.0.0.1", port=free)


async def test_close_is_idempotent_and_ends_reads(fake_desktop: FakeDesktop):
    connection = await open_vnc(fake_desktop)
    await connection.close()
    await connection.close()
    with pytest.raises(GuacdClosed):
        await connection.write(encode("nop"))


async def test_guacd_offers_cert_fingerprints(fake_desktop: FakeDesktop):
    reader, writer = await asyncio.open_connection("127.0.0.1", fake_desktop.guacd_port)
    try:
        writer.write(encode("select", "rdp"))
        await writer.drain()
        parser, received = Parser(), []
        async with asyncio.timeout(10):
            while not received:
                received = parser.feed(await reader.read(65_536))
    finally:
        writer.close()
    args, _ = received[0]
    assert args.opcode == "args"
    assert args.args[0].startswith("VERSION_")
    assert "cert-fingerprints" in args.args


async def test_guacd_runs_as_the_backends_user_and_answers(fake_desktop: FakeDesktop):
    result = subprocess.run(["docker", "exec", container_of("guacd"), "id", "-u"], text=True, capture_output=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "10001"
    connection = await open_rdp(fake_desktop)
    try:
        assert (await first_frame(connection)).opcode == "sync"
    finally:
        await connection.close()


def test_the_fake_desktops_clipboard(fake_desktop: FakeDesktop):
    fake_desktop.set_clipboard("copied on the desktop")
    assert fake_desktop.clipboard() == "copied on the desktop"
