"""The gateway's HTTP app: the MCP door behind the session token, and a health route. It is not part of app.main,
and it serves no documentation.

POST /mcp speaks MCP over Streamable HTTP, stateless, with JSON answers. The door checks the token and the agent
session before the MCP SDK reads the request; the tool handlers find the caller in the request's state, and the event
the door sets when the caller goes away. At its start the gateway ends the tool calls a stop left pending."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from mcp.server import Server, ServerRequestContext
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolRequestParams, CallToolResult, ListToolsResult, PaginatedRequestParams, TextContent, Tool
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from app.audit import record, source_of
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.gateway import audit, dispatch, tokens
from app.gateway.classifier import DecisionModel
from app.gateway.decision import DecisionModels
from app.gateway.dispatch import CallContext, ToolSpec
from app.gateway.embedding import EmbeddingModels
from app.gateway.executor_door import ExecutorDoor
from app.gateway.identity import INVALID_TOKEN, Refused, identify
from app.gateway.tokens import Purpose
from app.gateway.tools import tools_for

logger = logging.getLogger("app.gateway")

MAX_BODY = 256 * 1024
BEARER = "Bearer "
# The result's _meta key that names the call's tool_calls row, so the transcript can link it.
META_KEY = "megooitadmin/tool_call_id"

ToolsFor = Callable[[Purpose], Mapping[str, ToolSpec]]


class TooLarge(Exception):
    pass


async def _read_body(scope: Scope, receive: Receive) -> bytes | None:
    """The whole body, or None when the caller went away. TooLarge past MAX_BODY, by its Content-Length or as it is
    read."""
    headers = dict(scope["headers"])
    length = headers.get(b"content-length")
    if length is not None and length.isdigit() and int(length) > MAX_BODY:
        raise TooLarge
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        body += message.get("body", b"")
        if len(body) > MAX_BODY:
            raise TooLarge
        if not message.get("more_body", False):
            return bytes(body)


class McpDoor:
    """The /mcp endpoint as a raw ASGI app: Starlette keeps an endpoint that is not a function as one.

    After the body, the door alone reads the request's messages: a watcher passes each one on to the MCP SDK through a
    queue and sets the request's caller_gone at the HTTP disconnect, so a call that waits sees its caller leave."""

    def __init__(self, key: str, sessions: async_sessionmaker[AsyncSession], manager: StreamableHTTPSessionManager):
        self.key = key
        self.sessions = sessions
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            body = await _read_body(scope, receive)
        except TooLarge:
            await JSONResponse({"error": "too_large"}, 413)(scope, receive, send)
            return
        if body is None:
            return
        request = Request(scope)
        sent = request.headers.get("authorization", "")
        named = tokens.read(self.key, sent[len(BEARER) :]) if sent.startswith(BEARER) else None
        async with self.sessions() as session:
            try:
                if named is None:
                    raise Refused(INVALID_TOKEN)
                identity = await identify(session, *named)
            except Refused as refused:
                # record() last: it holds the audit chain lock until the commit.
                await record(session, audit.access_denied(source_of(request), refused.reason))
                await session.commit()
                logger.warning("access denied reason=%s", refused.reason)
                await JSONResponse({"error": refused.reason}, 401)(scope, receive, send)
                return
        caller_gone = asyncio.Event()
        state = scope.setdefault("state", {})
        state["identity"] = identity
        state["caller_gone"] = caller_gone
        messages: asyncio.Queue[Message] = asyncio.Queue()

        async def watch() -> None:
            while True:
                message = await receive()
                messages.put_nowait(message)
                if message["type"] == "http.disconnect":
                    caller_gone.set()
                    return

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await messages.get()

        watcher = asyncio.create_task(watch())
        try:
            await self.manager.handle_request(scope, replay, send)
        finally:
            watcher.cancel()


def list_tools(tools: ToolsFor):
    """The tools/list handler: the tools the caller's token opens."""

    async def handle(ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(name=spec.name, description=spec.description, input_schema=spec.arguments.model_json_schema())
                for spec in tools(ctx.request.state.identity.purpose).values()
            ]
        )

    return handle


def call_tool(sessions: async_sessionmaker[AsyncSession], tools: ToolsFor):
    """The tools/call handler: one dispatch per call, as the caller the door found. A tool the caller's token does not
    open is an unknown one. The answer is one JSON text, an MCP tool error when the tool refused, and its _meta names
    the call's tool_calls row when it has one."""

    async def handle(ctx: ServerRequestContext[Any], params: CallToolRequestParams) -> CallToolResult:
        request = ctx.request
        state = request.app.state
        identity = request.state.identity
        context = CallContext(
            model=state.model or await state.decision_models.model_now(),
            caller_gone=request.state.caller_gone,
            door=state.door,
            embedding=state.embedding_models,
        )
        answer = await dispatch.call(
            sessions,
            identity,
            params.name,
            params.arguments,
            source_of(request),
            tools(identity.purpose),
            context=context,
        )
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(answer.body))],
            is_error=not answer.ok,
            _meta={META_KEY: str(answer.tool_call_id)} if answer.tool_call_id else None,
        )

    return handle


def create_app(
    settings: Settings | None = None,
    *,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    model: DecisionModel | None = None,
    door: ExecutorDoor | None = None,
    tools: Mapping[str, ToolSpec] | None = None,
) -> FastAPI:
    """The app. `tools`, which a test gives, are served for every purpose instead of each purpose's own."""
    settings = settings or get_settings()
    key = tokens.check_key_setting(settings)
    sessions = sessions or SessionLocal
    by_purpose: ToolsFor = tools_for if tools is None else lambda purpose: tools

    server = Server(
        "megooitadmin-gateway", on_list_tools=list_tools(by_purpose), on_call_tool=call_tool(sessions, by_purpose)
    )
    manager = StreamableHTTPSessionManager(
        app=server,
        stateless=True,
        json_response=True,
        # Callers reach the gateway by its aliases on private networks; it publishes no port.
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The calls a stop left pending are ended once, by the process, before any listener starts (__main__).
        async with manager.run():
            yield

    app = FastAPI(title="MegooITAdmin gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.model = model
    app.state.decision_models = DecisionModels(sessions)
    app.state.embedding_models = EmbeddingModels(sessions)
    app.state.door = door or ExecutorDoor(settings.executor_url, settings.executor_token)

    @app.get("/health")
    async def health(request: Request) -> dict[str, str]:
        try:
            async with request.app.state.sessions() as session:
                await session.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError):
            logger.exception("health: the database could not be reached")
            raise HTTPException(503, "database_unavailable") from None
        return {"status": "ok"}

    app.router.routes.append(Route("/mcp", endpoint=McpDoor(key, sessions, manager), methods=["POST"]))
    return app
