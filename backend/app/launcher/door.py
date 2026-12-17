"""The launcher's door: GET /health and WS /sandbox, the one way the agent worker opens a sandbox. It is not part of
app.main, and it serves no documentation.

The token is checked before the socket opens. The first message names the agent, the session, its relay token and the
profile's model; nothing starts until it is checked (the model by its shape alone), the agent is on the list, the
project is under its limit and the image is present. Then the worker's binary frames go to the sandbox's stdin, its
stdout comes back as binary frames and its stderr as small text events, cut off after 64 KiB. However the connection
ends, the sandbox is removed. The door imports nothing of the database or the vault: app.executor.auth would pull in the
database, so the token check lives here."""

import asyncio
import codecs
import hmac
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, WebSocket
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from app.core.config import LauncherSettings
from app.launcher.agents import image_of
from app.launcher.runtime import AlreadyRunning, DockerUnavailable, Runtime, RuntimeFailed, Sandbox
from app.launcher import shape
from app.launcher.shape import container_name, sandbox_config
from app.relay import tokens

logger = logging.getLogger("app.launcher")

MIN_TOKEN = 32
FIRST_MESSAGE_SECONDS = 10
FIRST_KEYS = {"agent", "session_id", "relay_token", "model"}
STDERR_EVENT_BYTES = 4096
STDERR_TOTAL_BYTES = 64 * 1024
STDOUT, STDERR = 1, 2


def check_token_setting(settings: LauncherSettings) -> None:
    """A set token must be long enough. Unset or empty is allowed: the door then refuses every connection."""
    token = settings.launcher_token
    if token and len(token) < MIN_TOKEN:
        raise RuntimeError(f"LAUNCHER_TOKEN must be at least {MIN_TOKEN} characters, or unset to keep the door shut")


class Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _request(message: dict) -> tuple[str, UUID, str, str]:
    """The agent, the session, the relay token and the model of a first message, or Refused("bad_request")."""
    try:
        body = json.loads(message["text"]) if message.get("text") is not None else None
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) != FIRST_KEYS:
        raise Refused("bad_request")
    agent, session, relay_token, model = body["agent"], body["session_id"], body["relay_token"], body["model"]
    if not all(isinstance(value, str) for value in (agent, session, relay_token)) or not shape.model_ok(model):
        raise Refused("bad_request")
    try:
        session_id = UUID(session)
    except ValueError:
        raise Refused("bad_request") from None
    if not tokens.looks_like(relay_token, session_id):
        raise Refused("bad_request")
    return agent, session_id, relay_token, model


class StderrCutter:
    """Turns stderr into events of at most STDERR_EVENT_BYTES each, and after STDERR_TOTAL_BYTES into one stderr_cut
    and nothing more. A character split between two reads arrives whole."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._sent = 0
        self._cut = False

    def events(self, data: bytes) -> list[dict]:
        if self._cut:
            return []
        events: list[dict] = []
        rest = self._decoder.decode(data).encode()
        while rest:
            room = min(STDERR_EVENT_BYTES, STDERR_TOTAL_BYTES - self._sent)
            text = rest[:room].decode("utf-8", errors="ignore")
            if not text:
                self._cut = True
                events.append({"type": "stderr_cut"})
                break
            size = len(text.encode())
            self._sent += size
            rest = rest[size:]
            events.append({"type": "stderr", "text": text})
        return events


async def _stdin(websocket: WebSocket, sandbox: Sandbox) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        if message.get("bytes") is None:
            await _refuse(websocket, "bad_request")
            return
        await sandbox.write(message["bytes"])


async def _output(websocket: WebSocket, sandbox: Sandbox) -> None:
    stderr = StderrCutter()
    while (read := await sandbox.read()) is not None:
        stream, data = read
        if stream == STDOUT:
            await websocket.send_bytes(data)
        elif stream == STDERR:
            for event in stderr.events(data):
                await websocket.send_json(event)
    await websocket.send_json({"type": "exited", "code": await sandbox.exit_code()})
    await websocket.close(1000)


async def _refuse(websocket: WebSocket, reason: str) -> None:
    await websocket.send_json({"type": "refused", "reason": reason})
    await websocket.close(1000)


async def _end(runtime: Runtime, tasks: list[asyncio.Task], name: str | None) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    if name is None:
        return
    try:
        await runtime.remove(name)
    except (DockerUnavailable, RuntimeFailed):
        # The next start's sweep removes it.
        logger.warning("sandbox %s could not be removed", name, exc_info=True)


def create_app(settings: LauncherSettings, runtime: Runtime, project: str, network: str) -> FastAPI:
    check_token_setting(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        live = set(app.state.live)
        for connection in live:
            connection.cancel()
        await asyncio.gather(*live, return_exceptions=True)
        # Each connection removes its sandbox as it ends, even when cancelled while removing it.
        await asyncio.gather(*set(app.state.ending), return_exceptions=True)

    app = FastAPI(
        title="MegooITAdmin sandbox launcher", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings
    app.state.live = set()
    app.state.ending = set()
    starting = asyncio.Lock()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.websocket("/sandbox")
    async def sandbox(websocket: WebSocket) -> None:
        token = settings.launcher_token
        if not token:
            logger.warning("a connection reached the door, but LAUNCHER_TOKEN is not set: the door is shut")
            await websocket.send_denial_response(JSONResponse({"error": "no_caller_configured"}, 503))
            return
        given = websocket.headers.get("authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
            logger.warning("a connection reached the door with a missing or wrong token")
            await websocket.send_denial_response(JSONResponse({"error": "invalid_token"}, 401))
            return

        connection = asyncio.current_task()
        assert connection is not None
        app.state.live.add(connection)
        name: str | None = None
        tasks: list[asyncio.Task] = []
        try:
            await websocket.accept()
            try:
                try:
                    first = await asyncio.wait_for(websocket.receive(), FIRST_MESSAGE_SECONDS)
                except TimeoutError:
                    raise Refused("bad_request") from None
                if first["type"] == "websocket.disconnect":
                    return
                agent, session_id, relay_token, model = _request(first)
                image = image_of(settings, agent)
                if image is None:
                    raise Refused("unknown_agent")
                # One start at a time, so first messages arriving together cannot all pass the count.
                async with starting:
                    if await runtime.count(project) >= settings.launcher_max_sandboxes:
                        raise Refused("too_many_sandboxes")
                    if not await runtime.image_present(image):
                        raise Refused("image_missing")
                    config = sandbox_config(
                        settings,
                        image=image,
                        project=project,
                        network=network,
                        agent=agent,
                        session_id=session_id,
                        relay_token=relay_token,
                        model=model,
                    )
                    # From here the name is this connection's: a start that fails after its create leaves a
                    # container Docker never removes. Only AlreadyRunning names another connection's sandbox, which
                    # stays.
                    name = container_name(project, session_id)
                    try:
                        running = await runtime.start(name, config)
                    except AlreadyRunning:
                        name = None
                        raise
            except Refused as refused:
                await _refuse(websocket, refused.reason)
                return
            except AlreadyRunning:
                await _refuse(websocket, "already_running")
                return
            except DockerUnavailable:
                logger.warning("the Docker socket did not answer", exc_info=True)
                await _refuse(websocket, "docker_unavailable")
                return
            except RuntimeFailed:
                logger.warning("a sandbox did not start", exc_info=True)
                await _refuse(websocket, "start_failed")
                return

            await websocket.send_json({"type": "started"})
            tasks = [asyncio.create_task(_stdin(websocket, running)), asyncio.create_task(_output(websocket, running))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            # Shielded, so a cancel (the lifespan's) cannot cut the removal short; the lifespan waits for it.
            ending = asyncio.create_task(_end(runtime, tasks, name))
            app.state.ending.add(ending)
            ending.add_done_callback(app.state.ending.discard)
            try:
                await asyncio.shield(ending)
            finally:
                app.state.live.discard(connection)

    return app
