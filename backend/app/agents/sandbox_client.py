"""The worker's client of the launcher's door: one WebSocket for each sandbox.

open_sandbox() sends the agent's name, the session's ID, the session's relay token and the profile's model, and yields
the sandbox once the launcher says it started. The caller writes the agent's stdin and reads its stdout, its stderr and
its exit as frames. The sandbox lives as long as the connection. Not getting one is SandboxRefused with a reason:
sandboxes_off, launcher_unavailable, launcher_refused, or the launcher's own. Nothing here logs the relay token."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from app.core.config import Settings
from app.relay import tokens

OPEN_TIMEOUT = 10  # seconds, to open the connection
STARTED_TIMEOUT = 60  # seconds, for the launcher to create and start the sandbox
MAX_FRAME = 4 * 1024 * 1024
REFUSED_STATUSES = {401, 403, 503}  # the door's token check: wrong, or the door is shut


class SandboxRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Stdout:
    data: bytes


@dataclass(frozen=True)
class Stderr:
    text: str


@dataclass(frozen=True)
class Exited:
    code: int


Frame = Stdout | Stderr | Exited


class SandboxConnection:
    def __init__(self, websocket: ClientConnection) -> None:
        self._websocket = websocket
        self._ended = False

    async def write(self, data: bytes) -> None:
        await self._websocket.send(data)

    async def read(self) -> Frame:
        """The next frame; after Exited, or when the connection ends without one, EOFError."""
        while not self._ended:
            try:
                message = await self._websocket.recv()
            except ConnectionClosed:
                self._ended = True
                break
            if isinstance(message, bytes):
                return Stdout(message)
            event = json.loads(message)
            if event.get("type") == "stderr":
                return Stderr(event["text"])
            if event.get("type") == "exited":
                self._ended = True
                return Exited(event["code"])
            # stderr_cut, and any event this client does not know, is skipped.
        raise EOFError("the sandbox has ended")


async def _started(websocket: ClientConnection) -> None:
    try:
        message = await asyncio.wait_for(websocket.recv(), STARTED_TIMEOUT)
    except (ConnectionClosed, TimeoutError):
        raise SandboxRefused("launcher_unavailable") from None
    event = json.loads(message) if isinstance(message, str) else {}
    if event.get("type") == "refused":
        raise SandboxRefused(str(event.get("reason")))
    if event.get("type") != "started":
        raise SandboxRefused("launcher_unavailable")


@asynccontextmanager
async def open_sandbox(
    settings: Settings, agent: str, session_id: UUID, model: str
) -> AsyncIterator[SandboxConnection]:
    key = settings.relay_session_key
    if not settings.launcher_url or not key or len(key) < tokens.MIN_KEY:
        raise SandboxRefused("sandboxes_off")
    try:
        websocket = await connect(
            f"{settings.launcher_url}/sandbox",
            additional_headers={"Authorization": f"Bearer {settings.launcher_token or ''}"},
            open_timeout=OPEN_TIMEOUT,
            max_size=MAX_FRAME,
        )
    except InvalidStatus as status:
        code = status.response.status_code
        raise SandboxRefused("launcher_refused" if code in REFUSED_STATUSES else "launcher_unavailable") from None
    except (OSError, TimeoutError, WebSocketException):
        raise SandboxRefused("launcher_unavailable") from None
    try:
        first = {
            "agent": agent,
            "session_id": str(session_id),
            "relay_token": tokens.make(key, session_id),
            "model": model,
        }
        try:
            await websocket.send(json.dumps(first))
        except ConnectionClosed:
            raise SandboxRefused("launcher_unavailable") from None
        await _started(websocket)
        yield SandboxConnection(websocket)
    finally:
        await websocket.close()
