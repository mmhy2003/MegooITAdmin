"""Shared helpers of the gateway's tests: a throwaway session key, people and agent sessions, the gateway served on a
free port, and the MCP SDK's own client speaking to it with a session token."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx2
import uvicorn
from approvals_helpers import as_role
from auth_helpers import make_user
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.config import Settings, get_settings

TEST_KEY = "gateway-test-key-0123456789-abcdefghijk"  # a throwaway, 40 characters


def gateway_settings() -> Settings:
    return get_settings().model_copy(update={"gateway_session_key": TEST_KEY})


async def make_person(email: str, platform_role: str | None = None, disabled: bool = False) -> UUID:
    """Inserts a person who has not enrolled their second factor and returns their ID."""
    user, _ = await make_user(email=email, name=email, enrolled=False, platform_role=platform_role, disabled=disabled)
    return user.id


async def make_agent_session(user_id: UUID, *, ended: bool = False) -> UUID:
    """Inserts an agent session of the person as the owner and returns its ID; `ended` ends it now."""
    return await as_role(
        "INSERT INTO agent_sessions (id, user_id, profile_name, backend, model, ended_at)"
        " VALUES (gen_random_uuid(), :user, 'probe', 'litellm', 'probe-model',"
        " CASE WHEN :ended THEN now() END) RETURNING id",
        {"user": user_id, "ended": ended},
    )


@asynccontextmanager
async def running(app) -> AsyncIterator[str]:
    """Serves the app, its lifespan included, on 127.0.0.1 and a free port in this event loop, and yields its base
    URL."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="on", log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if task.done():
                await task
            await asyncio.sleep(0.01)
        host, port = server.servers[0].sockets[0].getsockname()[:2]
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def mcp_client(url: str, token: str) -> AsyncIterator[ClientSession]:
    """The MCP SDK's client of the gateway at `url`, sending the session token, initialized."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        streamable_http_client(url + "/mcp", http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session
