"""The worker's client of the tool gateway: the MCP SDK over HTTP, sending the agent session's token. It lists the tools
as the model's function definitions and calls them, reading each answer's JSON and the tool_calls row it names. A
refused token, a gateway that does not answer or a protocol failure is GatewayUnavailable."""

import json
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Tool

# The SDK's client logs each message whole at DEBUG: the arguments an agent sent, before anything redacted them.
logging.getLogger("mcp.client.streamable_http").setLevel(logging.INFO)

# The result's _meta key that names the call's tool_calls row, as the gateway writes it.
META_KEY = "megooitadmin/tool_call_id"
CONNECT_TIMEOUT = 30  # seconds; a call's answer may wait for people, so reading has no limit


class GatewayUnavailable(Exception):
    """The gateway refused the token, gave no answer, or broke the protocol."""


@dataclass(frozen=True)
class ToolAnswer:
    is_error: bool
    answer: Any
    tool_call_id: UUID | None  # None when the gateway wrote no row (an unknown tool)


def tool_definitions(tools: Sequence[Tool]) -> list[dict[str, Any]]:
    """The tools as the model's function definitions, sorted by name."""
    return [
        {
            "type": "function",
            "function": {"name": tool.name, "description": tool.description, "parameters": tool.input_schema},
        }
        for tool in sorted(tools, key=lambda tool: tool.name)
    ]


class GatewaySession:
    def __init__(self, session: ClientSession) -> None:
        self._session = session

    async def tools(self) -> list[dict[str, Any]]:
        try:
            listed = await self._session.list_tools()
        except Exception as error:
            raise GatewayUnavailable("list_tools") from error
        return tool_definitions(listed.tools)

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolAnswer:
        try:
            result = await self._session.call_tool(name, arguments)
        except Exception as error:
            raise GatewayUnavailable("call_tool") from error
        [content] = result.content
        try:
            answer = json.loads(content.text)
        except ValueError:
            answer = content.text
        row = (result.meta or {}).get(META_KEY)
        return ToolAnswer(is_error=bool(result.is_error), answer=answer, tool_call_id=UUID(row) if row else None)


def _leaves(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in _leaves(inner)]
    return [error]


@asynccontextmanager
async def connect(url: str, token: str) -> AsyncIterator[GatewaySession]:
    """An initialized MCP session with the gateway at `url`. Any failure to open it, and a GatewayUnavailable inside
    it, come out as one GatewayUnavailable; the caller's own failure comes out as it was raised, not in the SDK's task
    groups."""
    opened = False
    try:
        async with (
            httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(CONNECT_TIMEOUT, read=None)
            ) as http,
            streamable_http_client(url + "/mcp", http_client=http) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            opened = True
            yield GatewaySession(session)
    except Exception as error:
        leaves = _leaves(error)
        if not opened or any(isinstance(leaf, GatewayUnavailable) for leaf in leaves):
            raise GatewayUnavailable("connect" if not opened else "lost") from error
        if len(leaves) == 1 and leaves[0] is not error:
            raise leaves[0] from None
        raise
