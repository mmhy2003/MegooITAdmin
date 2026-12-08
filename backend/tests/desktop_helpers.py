"""Shared helpers of the desktop socket tests: a server of the fake desktop with its account, the desktop socket's
messages and instructions, and a session's recording as the Guacamole dump the replay streams."""

import asyncio
import json
from typing import Literal
from uuid import UUID

from auth_helpers import make_server, pin_host_key
from conftest import owner_session
from fake_desktop import PASSWORD, USER, VNC_PASSWORD, FakeDesktop
from remote_helpers import next_text
from sqlalchemy import select, update
from vault_door_helpers import open_column

from app.core.db import SessionLocal
from app.desktop.guac import Instruction, Parser
from app.inventory.models import Server
from app.remote import recording
from app.remote.models import RemoteSession

__all__ = ["desktop_server", "frames_until", "next_text", "open_desktop", "recording_dump"]


async def desktop_server(
    client, fake_desktop: FakeDesktop, group_id: UUID, protocol: Literal["rdp", "vnc"], name: str = "desk-1"
) -> tuple[Server, UUID]:
    """A server of the fake desktop in the group, and the id of the account a desktop signs in with, set up through
    `client` (a browser that manages the server). For rdp, a Windows server at its RDP port with its certificate
    pinned through the routes, and the account desk; for vnc, a Linux server with its VNC port, and the VNC password
    without a user name."""
    if protocol == "rdp":
        server = await make_server(group_id, name, address=fake_desktop.host, port=fake_desktop.rdp_port, os="windows")
        await pin_host_key(client, server.id)
        body = {"username": USER, "password": PASSWORD}
    else:
        server = await make_server(group_id, name, address=fake_desktop.host)
        async with SessionLocal() as db:
            settings = {"vnc_port": fake_desktop.vnc_port}
            await db.execute(update(Server).where(Server.id == server.id).values(connection_settings=settings))
            await db.commit()
        body = {"password": VNC_PASSWORD}
    added = await client.post(f"/api/servers/{server.id}/desktop-accounts", json=body)
    assert added.status_code == 201, added.text
    async with SessionLocal() as db:
        server = await db.get(Server, server.id)
    return server, UUID(added.json()["id"])


async def open_desktop(
    ws,
    server_id: UUID,
    account_id: UUID,
    reason: str | None = None,
    width: int = 1024,
    height: int = 768,
    dpi: int = 96,
) -> dict:
    """Asks the socket to open a desktop, and returns its first answer: accepted or refused."""
    message = {"type": "open", "server_id": str(server_id), "account_id": str(account_id), "reason": reason,
               "width": width, "height": height, "dpi": dpi}
    await ws.send(json.dumps(message))
    return await next_text(ws)


async def frames_until(ws, opcode: str, timeout: float = 30) -> list[Instruction]:
    """The instructions of the socket's binary frames up to and including the first with this opcode. Each frame
    holds whole instructions; a text message on the way fails the test."""
    parser, seen = Parser(), []
    try:
        async with asyncio.timeout(timeout):
            while True:
                message = await ws.recv()
                assert isinstance(message, bytes), f"{message} before {opcode}, after {len(seen)} instructions"
                instructions = [instruction for instruction, _ in parser.feed(message)]
                seen += instructions
                if any(instruction.opcode == opcode for instruction in instructions):
                    return seen
    except TimeoutError:
        raise AssertionError(f"no {opcode} within {timeout} s, after {len(seen)} instructions") from None


async def recording_dump(session_id: UUID) -> bytes:
    """A desktop session's recording as the replay streams it: its key read as the owner and opened, then the
    Guacamole dump."""
    async with owner_session() as session:
        sealed, size = (
            await session.execute(
                select(RemoteSession.recording_key, RemoteSession.recording_bytes).where(RemoteSession.id == session_id)
            )
        ).one()
    key = open_column("recording-key", session_id, sealed)
    return b"".join([part async for part in recording.guac_stream(session_id, key, size)])
