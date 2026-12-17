"""The model relay's HTTP app: every method and path but GET /health goes to the forwarder. It is not part of
app.main, and it serves no documentation.

The forwarder checks the path, the relay token and the session, and reads the body. While the profile has a token
budget, a session whose usage count has reached it is refused, and so is a generating request to an API family the
relay cannot count. A streaming Chat Completions request is asked for its usage. The forwarder then opens the
profile's key and resolves the API base's host once. It then sends the same method, path, query and body to that
address with the real key in the header the token came in, and streams the answer back unchanged as it comes, a
redirect included. A 2xx answer of an API family is read as it passes, and its tokens are added to the session's usage
count before its last bytes are passed on; an answer broken off counts what was read. Every refusal is
{"error": reason}; a refused token is audited. A request is logged as one line: its session, method, status and sizes,
never a body, a header or a query."""

import logging
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

import anyio
import httpx
from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from app.audit import record, source_of
from app.core.config import Settings
from app.core.db import SessionLocal
from app.relay import audit, identity, tokens, upstream, usage, usage_count
from app.relay.identity import INVALID_TOKEN, NO_KEY, NO_UPSTREAM, TOKEN_BUDGET, UNCOUNTED_API, Refused, Served
from app.relay.keys import KeyCache
from app.relay.upstream import NotAllowed, Unresolved, UpstreamGuard
from app.vault.crypto import VaultError
from app.vault.door import OpeningNotFound

logger = logging.getLogger("app.relay")

# httpx logs each request that gets an answer at INFO, with its whole address: the query a sandbox sent.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

CONNECT_SECONDS = 10
DEFAULT_PORTS = {"http": 80, "https": 443}


class TooLarge(Exception):
    pass


async def _read_body(scope: Scope, receive: Receive, limit: int) -> bytes | None:
    """The whole body, or None when the sandbox went away. TooLarge past `limit`, by its Content-Length or as it is
    read."""
    length = dict(scope["headers"]).get(b"content-length")
    if length is not None and length.isdigit() and int(length) > limit:
        raise TooLarge
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        body += message.get("body", b"")
        if len(body) > limit:
            raise TooLarge
        if not message.get("more_body", False):
            return bytes(body)


async def _refuse(scope: Scope, receive: Receive, send: Send, reason: str, status: int) -> None:
    await JSONResponse({"error": reason}, status)(scope, receive, send)


class Forwarder:
    """Every path but /health, as a raw ASGI app: Starlette keeps an endpoint that is not a function as one."""

    def __init__(
        self,
        settings: Settings,
        key: str,
        sessions: async_sessionmaker[AsyncSession],
        keys: KeyCache,
        guard: UpstreamGuard,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self.settings = settings
        self.key = key
        self.sessions = sessions
        self.keys = keys
        self.guard = guard
        self.transport = transport

    async def _served(self, request: Request, token: str | None) -> Served | Refused:
        """The session the token serves, or why not; a 401 or 403 is audited."""
        session_id = tokens.session_of(self.key, token) if token is not None else None
        async with self.sessions() as db:
            try:
                if session_id is None:
                    raise Refused(INVALID_TOKEN, 401)
                return await identity.served(db, session_id)
            except Refused as refused:
                if refused.status in (401, 403):
                    # record() last: it holds the audit chain lock until the commit.
                    await record(db, audit.access_denied(source_of(request), refused.reason))
                    await db.commit()
                    logger.warning("access denied reason=%s", refused.reason)
                return refused

    async def _count(self, served: Served, family: str, reader: usage.UsageReader) -> None:
        """Adds what the reader read to the session's usage count; nothing read is logged and not written. A count
        that cannot be written is logged, never raised."""
        if not reader.seen:
            logger.warning("relay session=%s family=%s: no usage read", served.session_id, family)
            return
        try:
            async with self.sessions() as db:
                await usage_count.add(db, served.session_id, reader.input_tokens, reader.output_tokens)
        except (SQLAlchemyError, OSError):
            logger.warning("relay session=%s: the usage count could not be written", served.session_id)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        raw_path = scope.get("raw_path") or scope["path"].encode()
        if not upstream.check_path(raw_path):
            await _refuse(scope, receive, send, "bad_path", 400)
            return
        request = Request(scope)
        credential = upstream.credential_of(scope["headers"])
        try:
            served = await self._served(request, credential[1] if credential else None)
        except (SQLAlchemyError, OSError):
            logger.exception("the database could not be reached")
            await _refuse(scope, receive, send, "database_unavailable", 503)
            return
        if isinstance(served, Refused):
            await _refuse(scope, receive, send, served.reason, served.status)
            return
        try:
            body = await _read_body(scope, receive, self.settings.relay_max_body_bytes())
        except TooLarge:
            await _refuse(scope, receive, send, "too_large", 413)
            return
        if body is None:
            return
        method, path = scope["method"], scope["path"]
        family = usage.family_of(method, path)
        if served.token_budget is not None:
            if served.tokens_used >= served.token_budget:
                await _refuse(scope, receive, send, TOKEN_BUDGET, 409)
                return
            if family is None and not usage.passes_uncounted(method, path):
                await _refuse(scope, receive, send, UNCOUNTED_API, 409)
                return
        body = usage.with_usage_option(family, body)
        try:
            key = await self.keys.get(served.profile_id, served.key_changed_at)
        except OpeningNotFound:
            await _refuse(scope, receive, send, NO_KEY, 409)
            return
        except VaultError:
            await _refuse(scope, receive, send, "vault_unavailable", 503)
            return
        base = urlsplit(served.api_base)
        if base.scheme not in DEFAULT_PORTS or not base.hostname:
            await _refuse(scope, receive, send, NO_UPSTREAM, 409)
            return
        port = base.port or DEFAULT_PORTS[base.scheme]
        try:
            address = await self.guard.address_for(base.hostname, port)
        except NotAllowed:
            await _refuse(scope, receive, send, "upstream_not_allowed", 409)
            return
        except Unresolved:
            await _refuse(scope, receive, send, "upstream_unreachable", 502)
            return

        assert credential is not None  # a served session came with a token
        target = base.path.rstrip("/").encode() + raw_path
        if scope["query_string"]:
            target += b"?" + scope["query_string"]
        headers = upstream.outgoing_headers(scope["headers"], credential[0], key.reveal().decode())
        headers.append(("host", base.hostname + (f":{base.port}" if base.port else "")))
        outgoing = httpx.Request(
            scope["method"],
            httpx.URL(scheme=base.scheme, host=str(address), port=port, raw_path=target),
            headers=headers,
            content=body,
            extensions={"sni_hostname": base.hostname} if base.scheme == "https" else {},
        )
        timeout = httpx.Timeout(self.settings.relay_upstream_timeout_seconds, connect=CONNECT_SECONDS)
        client = httpx.AsyncClient(transport=self.transport, follow_redirects=False, timeout=timeout, trust_env=False)
        received = 0
        status = None
        reader: usage.UsageReader | None = None
        counted = False

        async def count() -> None:
            nonlocal counted
            if reader is not None and not counted:
                counted = True
                assert family is not None
                # Shielded: a sandbox that goes away during the write must not lose the count.
                with anyio.CancelScope(shield=True):
                    await self._count(served, family, reader)

        try:
            try:
                answer = await client.send(outgoing, stream=True)
            except httpx.TimeoutException:
                status = 504
                await _refuse(scope, receive, send, "upstream_timeout", 504)
                return
            except httpx.TransportError:
                status = 502
                await _refuse(scope, receive, send, "upstream_unreachable", 502)
                return
            status = answer.status_code
            if family is not None and 200 <= status < 300:
                streamed = "text/event-stream" in answer.headers.get("content-type", "")
                reader = usage.UsageReader(family, streamed=streamed)

            async def chunks() -> AsyncIterator[bytes]:
                # A counted answer's chunk is held until the next one arrives, so the count lands before its last
                # bytes.
                nonlocal received
                held = None
                try:
                    async for chunk in answer.aiter_raw():
                        received += len(chunk)
                        if reader is None:
                            yield chunk
                            continue
                        # Read before the held chunk is passed on: a sandbox gone during that send still counts it.
                        reader.feed(chunk)
                        if held is not None:
                            yield held
                        held = chunk
                        if reader.complete:
                            await count()
                except httpx.TransportError:
                    logger.warning("relay session=%s: the provider's answer broke off", served.session_id)
                if reader is not None:
                    reader.finish()
                    await count()
                if held is not None:
                    yield held

            response = StreamingResponse(chunks(), status_code=answer.status_code)
            response.raw_headers = [
                (name.encode("latin-1"), value.encode("latin-1"))
                for name, value in upstream.response_headers(answer.headers.raw)
            ]
            try:
                await response(scope, receive, send)
            finally:
                await answer.aclose()
        finally:
            await count()
            await client.aclose()
            logger.info(
                "relay session=%s method=%s status=%s sent=%d received=%d",
                served.session_id,
                scope["method"],
                status,
                len(body),
                received,
            )


def create_app(
    settings: Settings,
    *,
    sessions: async_sessionmaker[AsyncSession] = SessionLocal,
    keys: KeyCache | None = None,
    guard: UpstreamGuard | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    key = tokens.check_key_setting(settings)
    keys = keys or KeyCache()
    guard = guard or UpstreamGuard.from_proc()

    app = FastAPI(title="MegooITAdmin model relay", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.sessions = sessions

    @app.get("/health")
    async def health(request: Request) -> dict[str, str]:
        try:
            async with request.app.state.sessions() as session:
                await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError):
            logger.exception("health: the database could not be reached")
            raise HTTPException(503, "database_unavailable") from None
        return {"status": "ok"}

    app.router.routes.append(Route("/{path:path}", endpoint=Forwarder(settings, key, sessions, keys, guard, transport)))
    return app
