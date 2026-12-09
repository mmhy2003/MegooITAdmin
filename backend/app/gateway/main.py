"""The gateway's HTTP app: the MCP door behind the session token, and a health route. It is not part of app.main,
and it serves no documentation.

POST /mcp speaks MCP over Streamable HTTP, stateless, with JSON answers. The door checks the token and the agent
session before the MCP SDK reads the request; the tool handlers find the caller in the request's state."""

import json
import logging
import socket
from collections.abc import AsyncIterator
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
from app.gateway.identity import INVALID_TOKEN, Refused, identify
from app.gateway.tools import TOOLS

logger = logging.getLogger("app.gateway")

CORE_ALIAS = "gateway-core"
SANDBOX_ALIAS = "gateway-sandbox"
MAX_BODY = 256 * 1024
BEARER = "Bearer "


def address_of(alias: str) -> str:
    """The gateway's own address on a network: its alias there resolved, as the callers resolve it."""
    return socket.gethostbyname(alias)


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
    """The /mcp endpoint as a raw ASGI app: Starlette keeps an endpoint that is not a function as one."""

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
        session_id = tokens.session_of(self.key, sent[len(BEARER) :]) if sent.startswith(BEARER) else None
        async with self.sessions() as session:
            try:
                if session_id is None:
                    raise Refused(INVALID_TOKEN)
                identity = await identify(session, session_id)
            except Refused as refused:
                # record() last: it holds the audit chain lock until the commit.
                await record(session, audit.access_denied(source_of(request), refused.reason))
                await session.commit()
                logger.warning("access denied reason=%s", refused.reason)
                await JSONResponse({"error": refused.reason}, 401)(scope, receive, send)
                return
        scope.setdefault("state", {})["identity"] = identity

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.manager.handle_request(scope, replay, send)


async def list_tools(ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None) -> ListToolsResult:
    return ListToolsResult(
        tools=[
            Tool(name=spec.name, description=spec.description, input_schema=spec.arguments.model_json_schema())
            for spec in TOOLS.values()
        ]
    )


def call_tool(sessions: async_sessionmaker[AsyncSession]):
    """The tools/call handler: one dispatch per call, as the caller the door found. The answer is one JSON text, an
    MCP tool error when the tool refused."""

    async def handle(ctx: ServerRequestContext[Any], params: CallToolRequestParams) -> CallToolResult:
        request = ctx.request
        answer = await dispatch.call(
            sessions, request.state.identity, params.name, params.arguments, source_of(request), TOOLS
        )
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(answer.body))], is_error=not answer.ok)

    return handle


def create_app(
    settings: Settings | None = None,
    *,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    model: DecisionModel | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    key = tokens.check_key_setting(settings)
    sessions = sessions or SessionLocal

    server = Server("megooitadmin-gateway", on_list_tools=list_tools, on_call_tool=call_tool(sessions))
    manager = StreamableHTTPSessionManager(
        app=server,
        stateless=True,
        json_response=True,
        # Callers reach the gateway by its aliases on private networks; it publishes no port.
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with manager.run():
            yield

    app = FastAPI(title="MegooITAdmin gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.model = model
    app.state.decision_models = DecisionModels(sessions)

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
