"""Shared helpers of the model relay's tests: a throwaway relay key, a stand-in provider that records what reached it
and answers by the last part of its path, and the relay app with the in-process vault door opened as the caller
relay."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from gateway_helpers import running
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route
from vault_door_helpers import RELAY_TOKEN, caller_door, vault_app

from app.core.config import get_settings
from app.relay.keys import KeyCache
from app.relay.main import create_app
from app.relay.upstream import UpstreamGuard

KEY = "relay-test-key-0123456789-abcdefghijklm"  # a throwaway, 40 characters

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
CHUNKS = [b"data: one\n\n", b"data: two\n\n", b"data: three\n\n"]
CHUNK_GAP = 0.3
SLOW_SECONDS = 2.0


class Upstream:
    """A provider on 127.0.0.1: it records each request as {method, path, query, headers (lower-case), body}. A path
    that ends in /stream answers three event-stream chunks 0.3 s apart, /redirect a 302 to a closed port, /slow after
    two seconds, and any other one JSON."""

    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        self.app = Starlette(routes=[Route("/{path:path}", self._answer, methods=METHODS)])

    async def _answer(self, request: Request) -> Response:
        self.received.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": request.url.query,
                "headers": {name.lower(): value for name, value in request.headers.items()},
                "body": await request.body(),
            }
        )
        last = request.url.path.rsplit("/", 1)[-1]
        if last == "stream":

            async def chunks() -> AsyncIterator[bytes]:
                for index, chunk in enumerate(CHUNKS):
                    if index:
                        await asyncio.sleep(CHUNK_GAP)
                    yield chunk

            return StreamingResponse(chunks(), media_type="text/event-stream")
        if last == "redirect":
            return RedirectResponse("http://127.0.0.1:1/x", status_code=302)
        if last == "slow":
            await asyncio.sleep(SLOW_SECONDS)
        return JSONResponse({"answer": "from the provider"}, status_code=200)

    @asynccontextmanager
    async def serving(self) -> AsyncIterator[str]:
        """Serves the provider on a free port and yields its base URL."""
        async with running(self.app) as url:
            yield url


def relay_app(relay_sessions, executor_sessions, *, settings: dict[str, Any] | None = None, **kw):
    """The relay with KEY, the relay role's sessions, a key cache over the in-process vault door opened with the
    relay's token, and a guard that lets it reach 127.0.0.1. `settings` updates the settings; `kw` replaces
    create_app's own arguments."""
    door = caller_door(vault_app(executor_sessions), RELAY_TOKEN)
    options: dict[str, Any] = {
        "sessions": relay_sessions,
        "keys": KeyCache(door=lambda: door),
        "guard": UpstreamGuard([], allow_loopback=True),
    }
    options.update(kw)
    updated = get_settings().model_copy(update={"relay_session_key": KEY, **(settings or {})})
    return create_app(updated, **options)
