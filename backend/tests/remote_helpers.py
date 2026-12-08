"""Shared helpers of the terminal tests: a server's terminal accounts, a group's policy, the session rows and the
source of a signed-in browser, a terminal socket's messages and a session's recording."""

import asyncio
import json
from uuid import UUID

from auth_helpers import make_server, pin_host_key
from conftest import owner_session
from sqlalchemy import select, update
from vault_door_helpers import open_column

from app.audit import Source
from app.core.db import SessionLocal
from app.inventory.models import Server, ServerGroup
from app.remote import recording
from app.remote.models import RemoteSession
from app.remote.policy import SessionPolicy, apply_policy


async def set_accounts(server_id: UUID, accounts: list[str], username: str = "megoo") -> None:
    """Sets the server's terminal accounts, with `username` as its login account, without events."""
    async with SessionLocal() as db:
        settings = {"username": username, "terminal_accounts": accounts}
        await db.execute(update(Server).where(Server.id == server_id).values(connection_settings=settings))
        await db.commit()


async def set_policy(group_id: UUID, policy: SessionPolicy) -> None:
    """Replaces the group's remote access policy, without events."""
    async with SessionLocal() as db:
        group = await db.get(ServerGroup, group_id)
        apply_policy(group, policy)
        await db.commit()


async def session_rows() -> list[RemoteSession]:
    """Every remote_sessions row, oldest first, read as the owner."""
    async with owner_session() as session:
        query = select(RemoteSession).order_by(RemoteSession.started_at, RemoteSession.id)
        return list((await session.scalars(query)).all())


def a_source() -> Source:
    return Source(ip="127.0.0.1", auth_method="password", mfa=True)


async def terminal_server(client, fake_server, group_id: UUID, accounts=("ops",), name: str = "shell-1") -> Server:
    """A server at the fake sshd in the group, its host key pinned through `client` (a browser that manages it), with
    these terminal accounts."""
    server = await make_server(group_id, name, address=fake_server.host, port=fake_server.port)
    await pin_host_key(client, server.id)
    await set_accounts(server.id, list(accounts))
    return server


async def recording_events(session_id: UUID) -> list[recording.RecEvent]:
    """The events of a session's recording: its key read as the owner and opened, its replay stream decoded."""
    async with owner_session() as session:
        sealed = await session.scalar(select(RemoteSession.recording_key).where(RemoteSession.id == session_id))
    key = open_column("recording-key", session_id, sealed)
    played = b"".join([part async for part in recording.stream(session_id, key)])
    assert played.startswith(recording.MAGIC)
    return recording.decode(played[len(recording.MAGIC) :])


async def next_text(ws, timeout: float = 5) -> dict:
    """The next JSON text message of a terminal socket, past any output in binary frames."""
    async with asyncio.timeout(timeout):
        while True:
            message = await ws.recv()
            if isinstance(message, str):
                return json.loads(message)


async def open_terminal(
    ws, server_id: UUID, account: str = "ops", reason: str | None = None, cols: int = 80, rows: int = 24
) -> dict:
    """Asks the socket to open a terminal, and returns its first answer: accepted or refused."""
    message = {"type": "open", "server_id": str(server_id), "account": account, "reason": reason, "cols": cols,
               "rows": rows}
    await ws.send(json.dumps(message))
    return await next_text(ws)


async def read_until(ws, needle: bytes, timeout: float = 5) -> bytes:
    """The terminal's output up to and including `needle`. A text message on the way fails the test."""
    seen = b""
    try:
        async with asyncio.timeout(timeout):
            while needle not in seen:
                message = await ws.recv()
                assert isinstance(message, bytes), f"{message} before {needle!r}, after {seen!r}"
                seen += message
    except TimeoutError:
        raise AssertionError(f"no {needle!r} within {timeout} s: {seen!r}") from None
    return seen
