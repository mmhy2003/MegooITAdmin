"""The test agent: an ACP agent image made only for the checks. Its model is the checks' model stub, reached through the
model relay, and it never runs on a real instance.

It speaks ACP on stdin and stdout with the SDK the backend uses. It says it takes HTTP MCP servers and a system prompt.
On a prompt it opens the MCP server named "megooitadmin" that session/new gave it, lists its tools, and loops: it asks
the model at MEGOO_RELAY_URL with MEGOO_RELAY_TOKEN (Chat Completions, streamed), sends each piece of the reply as a
message chunk, and for each tool call the model asks for, reports the call, asks permission, calls the tool and reports
its result. A reply without tool calls ends the turn. Only acp, mcp, httpx2 and the standard library are imported.
"""

import asyncio
import json
import os
from typing import Any

import httpx2
from acp import PROTOCOL_VERSION, Agent, RequestError, run_agent
from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    AllowedOutcome,
    InitializeResponse,
    McpCapabilities,
    NewSessionResponse,
    PermissionOption,
    PromptResponse,
    SessionCapabilities,
    SessionSystemPromptCapabilities,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
)
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SERVER_NAME = "megooitadmin"
SESSION_ID = "test-1"
MODEL = "megoo-stub"
MAX_ROUNDS = 20
TIMEOUT = httpx2.Timeout(30, read=None)  # a tool call may wait for people
PERMISSION_OPTIONS = [
    PermissionOption(option_id="allow", name="Allow", kind="allow_once"),
    PermissionOption(option_id="reject", name="Reject", kind="reject_once"),
]


def _text(blocks: Any) -> str:
    return "".join(block.text for block in blocks or () if isinstance(block, TextContentBlock))


class TestAgent(Agent):
    def __init__(self, relay_url: str, relay_token: str) -> None:
        self._relay_url = relay_url.rstrip("/")
        self._relay_token = relay_token
        self._server: Any = None
        self._system_prompt: str | None = None

    def on_connect(self, conn: Any) -> None:
        self._conn = conn

    async def initialize(self, protocol_version: int, client_capabilities=None, client_info=None, **kwargs):
        capabilities = AgentCapabilities(
            mcp_capabilities=McpCapabilities(http=True),
            session_capabilities=SessionCapabilities(system_prompt=SessionSystemPromptCapabilities()),
        )
        return InitializeResponse(protocol_version=PROTOCOL_VERSION, agent_capabilities=capabilities)

    async def new_session(self, cwd: str, mcp_servers=None, system_prompt=None, **kwargs):
        self._server = next(
            (s for s in mcp_servers or () if getattr(s, "type", None) == "http" and s.name == SERVER_NAME), None
        )
        self._system_prompt = _text(system_prompt.content) if system_prompt is not None else None
        return NewSessionResponse(session_id=SESSION_ID)

    async def prompt(self, session_id: str, prompt, **kwargs):
        messages: list[dict[str, Any]] = []
        if self._system_prompt:
            messages.append({"role": "system", "content": self._system_prompt})
        messages.append({"role": "user", "content": _text(prompt)})
        headers = {header.name: header.value for header in self._server.headers}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=TIMEOUT) as mcp_http,
            streamable_http_client(self._server.url, http_client=mcp_http) as (read, write),
            ClientSession(read, write) as tools_session,
            httpx2.AsyncClient(timeout=TIMEOUT) as model_http,
        ):
            await tools_session.initialize()
            listed = await tools_session.list_tools()
            tools = [
                {
                    "type": "function",
                    "function": {"name": tool.name, "description": tool.description, "parameters": tool.input_schema},
                }
                for tool in listed.tools
            ]
            for _ in range(MAX_ROUNDS):
                text, calls = await self._ask_model(model_http, session_id, messages, tools)
                if not calls:
                    return PromptResponse(stop_reason="end_turn")
                messages.append({"role": "assistant", "content": text or None, "tool_calls": calls})
                for call in calls:
                    messages.append(await self._run_tool(tools_session, session_id, call))
        return PromptResponse(stop_reason="max_turn_requests")

    async def _ask_model(self, http: httpx2.AsyncClient, session_id: str, messages: list, tools: list):
        """Streams one answer of the model: each content piece goes out as a message chunk. Gives the text and the
        tool calls, as the assistant message lists them."""
        body = {"model": MODEL, "messages": messages, "tools": tools, "stream": True}
        headers = {"Authorization": f"Bearer {self._relay_token}"}
        text = ""
        calls: dict[int, dict[str, Any]] = {}
        async with http.stream("POST", f"{self._relay_url}/chat/completions", json=body, headers=headers) as answer:
            if answer.status_code != 200:
                raise RequestError.internal_error({"status": answer.status_code})
            async for line in answer.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                for choice in chunk.get("choices") or ():
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        text += delta["content"]
                        piece = AgentMessageChunk(
                            session_update="agent_message_chunk",
                            content=TextContentBlock(type="text", text=delta["content"]),
                        )
                        await self._conn.session_update(session_id=session_id, update=piece)
                    for part in delta.get("tool_calls") or ():
                        empty = {"id": None, "type": "function", "function": {"name": "", "arguments": ""}}
                        call = calls.setdefault(part.get("index", 0), empty)
                        call["id"] = part.get("id") or call["id"]
                        function = part.get("function") or {}
                        call["function"]["name"] += function.get("name") or ""
                        call["function"]["arguments"] += function.get("arguments") or ""
        return text, [calls[index] for index in sorted(calls)]

    async def _run_tool(self, tools_session: ClientSession, session_id: str, call: dict[str, Any]) -> dict[str, Any]:
        """Reports the call, asks permission, calls the tool and reports its result. Gives the tool message."""
        call_id, name = call["id"], call["function"]["name"]
        try:
            arguments = json.loads(call["function"]["arguments"] or "{}")
        except ValueError:
            arguments = {}
        start = ToolCallStart(
            session_update="tool_call", tool_call_id=call_id, title=name, status="pending", raw_input=arguments
        )
        await self._conn.session_update(session_id=session_id, update=start)
        asked = await self._conn.request_permission(
            session_id=session_id,
            tool_call=ToolCallUpdate(tool_call_id=call_id, title=name),
            options=PERMISSION_OPTIONS,
        )
        outcome = asked.outcome
        if not (isinstance(outcome, AllowedOutcome) and outcome.option_id == "allow"):
            result, failed = {"error": "not_allowed"}, True
        else:
            called = await tools_session.call_tool(name, arguments)
            content = "".join(getattr(item, "text", "") for item in called.content)
            try:
                result = json.loads(content)
            except ValueError:
                result = content
            failed = bool(called.is_error)
        done = ToolCallProgress(
            session_update="tool_call_update",
            tool_call_id=call_id,
            status="failed" if failed else "completed",
            raw_output=result,
        )
        await self._conn.session_update(session_id=session_id, update=done)
        content = f'<tool-data tool="{name}">\n{json.dumps(result)}\n</tool-data>'
        return {"role": "tool", "tool_call_id": call_id, "content": content}


async def serve(agent: TestAgent, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Runs the agent over the given streams: it reads the client's messages from `reader` and writes to `writer`."""
    await run_agent(agent, writer, reader)


def main() -> None:
    agent = TestAgent(os.environ["MEGOO_RELAY_URL"], os.environ["MEGOO_RELAY_TOKEN"])
    asyncio.run(run_agent(agent))


if __name__ == "__main__":
    main()
