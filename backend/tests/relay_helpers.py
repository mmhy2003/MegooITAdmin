"""Shared helpers of the model relay's tests: a throwaway relay key, a stand-in provider that records what reached it
and answers by the last part of its path (a recorded answer for an API family when one is set), and the relay app with
the in-process vault door opened as the caller relay."""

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

# A recorded answer: (content type, [chunks]) or (content type, [chunks], status). A float among the chunks is a pause
# of that many seconds.
Answer = tuple[str, list[bytes | float]] | tuple[str, list[bytes | float], int]

# A streamed answer with usage for each API family, by the last part of its path: what a provider sends.
ANSWERS: dict[str, Answer] = {
    "completions": (
        "text/event-stream",
        [
            b'data: {"choices": [{"delta": {"content": "hi"}}], "usage": null}\n\n',
            b'data: {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}\n\n',
            b"data: [DONE]\n\n",
        ],
    ),
    "messages": (
        "text/event-stream",
        [
            b'event: message_start\ndata: {"type": "message_start", "message": {"usage": {"input_tokens": 11, '
            b'"output_tokens": 1}}}\n\n',
            b'event: message_delta\ndata: {"type": "message_delta", "usage": {"output_tokens": 7}}\n\n',
            b'event: message_stop\ndata: {"type": "message_stop"}\n\n',
        ],
    ),
    "responses": (
        "text/event-stream",
        [
            b'event: response.created\ndata: {"type": "response.created"}\n\n',
            b'event: response.completed\ndata: {"type": "response.completed", "response": {"usage": '
            b'{"input_tokens": 11, "output_tokens": 7}}}\n\n',
        ],
    ),
}


class Upstream:
    """A provider on 127.0.0.1: it records each request as {method, path, query, headers (lower-case), body}. A path
    that ends in /stream answers three event-stream chunks 0.3 s apart, /redirect a 302 to a closed port, /slow after
    two seconds, and any other one JSON. A path that ends in /chat/completions, /messages or /responses answers
    `answers[last part]`, an Answer, when it is set (ANSWERS has one with usage for each)."""

    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        self.answers: dict[str, Answer] = {}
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
        if last in self.answers and request.url.path.endswith(("/chat/completions", "/messages", "/responses")):
            content_type, recorded, *status = self.answers[last]

            async def answer() -> AsyncIterator[bytes]:
                for chunk in recorded:
                    if isinstance(chunk, float):
                        await asyncio.sleep(chunk)
                    else:
                        yield chunk

            return StreamingResponse(answer(), status_code=status[0] if status else 200, media_type=content_type)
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
