"""Shared helpers of the gateway's tests: a throwaway session key, people and agent sessions, a small inventory, the
gateway served on a free port (alone, or with the executor's door), servers at the fake server's address, and the MCP
SDK's own client speaking to it with a session token."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx2
import uvicorn
from approvals_helpers import as_role
from auth_helpers import add_grant, make_group, make_server, make_user
from conftest import owner_session
from executor_helpers import DOOR_TOKEN, door_app
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import func, select, update

from app.core.config import Settings, get_settings
from app.gateway import tokens
from app.gateway.main import create_app
from app.inventory.models import Server, ServerStatus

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
async def gateway_with_executor(gateway_sessions, executor_sessions) -> AsyncIterator[str]:
    """Serves the executor's door and the gateway that reaches it with the door's token, and yields the gateway's
    base URL."""
    async with running(door_app(executor_sessions)) as door_url:
        settings = gateway_settings().model_copy(update={"executor_url": door_url, "executor_token": DOOR_TOKEN})
        async with running(create_app(settings, sessions=gateway_sessions)) as url:
            yield url


async def fake_server_in(fake_server, group_id: UUID, name: str) -> Server:
    """A server of the group at the fake server's address, signing in as megoo, with the fake server's host key
    pinned."""
    server = await make_server(group_id, name, address=fake_server.host, port=fake_server.port)
    async with owner_session() as session:
        await session.execute(
            update(Server)
            .where(Server.id == server.id)
            .values(
                host_key=fake_server.host_key(),
                host_key_pinned_at=func.now(),
                connection_settings={"username": "megoo"},
            )
        )
        await session.commit()
        return (await session.execute(select(Server).where(Server.id == server.id))).scalar_one()


@asynccontextmanager
async def mcp_client(url: str, token: str, timeout: float = 120) -> AsyncIterator[ClientSession]:
    """The MCP SDK's client of the gateway at `url`, sending the session token, initialized. A call may wait up to
    `timeout` seconds for its answer: a proposal waits for people."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(timeout)) as http,
        streamable_http_client(url + "/mcp", http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield session


async def call(session: ClientSession, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, Any]:
    """Calls a tool and returns its error flag and its one JSON text, decoded."""
    result = await session.call_tool(name, arguments)
    [content] = result.content
    return bool(result.is_error), json.loads(content.text)


@dataclass(frozen=True)
class Inventory:
    """Two groups with one server each, and three people with an open agent session each: an Owner, an Admin of
    staging only and an Operator of staging only. The tokens are signed with TEST_KEY."""

    staging: Server
    production: Server
    owner: UUID
    admin: UUID
    operator: UUID
    owner_token: str
    admin_token: str
    operator_token: str
    admin_session: UUID


async def make_inventory() -> Inventory:
    staging_group = await make_group("staging")
    production_group = await make_group("production")
    staging = await make_server(staging_group.id, "web-1", address="10.20.30.41", role="web", tags=("nginx", "eu"))
    production = await make_server(production_group.id, "db-1", address="10.20.30.42", os="windows", tags=("pg", "eu"))
    async with owner_session() as session:
        session.add(ServerStatus(server_id=staging.id, state="reachable", last_sample_at=func.now()))
        session.add(ServerStatus(server_id=production.id, state="unreachable", reason="no_samples"))
        await session.commit()
    owner = await make_person("owner@example.com", platform_role="owner")
    admin = await make_person("admin@example.com")
    operator = await make_person("operator@example.com")
    await add_grant(admin, staging_group.id, "admin")
    await add_grant(operator, staging_group.id, "operator")
    owner_agent, admin_agent, operator_agent = [
        await make_agent_session(person) for person in (owner, admin, operator)
    ]
    return Inventory(
        staging=staging,
        production=production,
        owner=owner,
        admin=admin,
        operator=operator,
        owner_token=tokens.make(TEST_KEY, owner_agent),
        admin_token=tokens.make(TEST_KEY, admin_agent),
        operator_token=tokens.make(TEST_KEY, operator_agent),
        admin_session=admin_agent,
    )
