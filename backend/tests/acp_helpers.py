"""Shared helpers of the ACP tests: a sandbox that runs an ACP agent in-process over a loopback socket, the callables
that stand for open_sandbox() with it (or refuse), and a scripted agent that records what the client offered it and
plays a list of actions on each prompt."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from acp import PROTOCOL_VERSION, Agent, run_agent
from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    AllowedOutcome,
    ContentToolCallContent,
    ImageContentBlock,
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

from app.agents.sandbox_client import Exited, Frame, SandboxRefused, Stdout


class LoopbackSandbox:
    """Duck-types SandboxConnection: the agent runs with the SDK's run_agent over the server side of a loopback socket,
    and the client side is read in chunks of at most `chunk` bytes. EOF reads as Exited(0), then EOFError."""

    def __init__(self, agent: Agent, *, chunk: int = 65536) -> None:
        self.agent = agent
        self.chunk = chunk
        self._ended = False
        self._agent_task: asyncio.Task | None = None

    async def open(self) -> "LoopbackSandbox":
        connected = asyncio.Event()

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self.agent.writer = writer
            self._agent_task = asyncio.current_task()
            connected.set()
            try:
                await run_agent(self.agent, writer, reader)
            finally:
                writer.close()

        self._server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self._reader, self._writer = await asyncio.open_connection("127.0.0.1", port)
        await connected.wait()
        return self

    async def write(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def read(self) -> Frame:
        if self._ended:
            raise EOFError("the sandbox has ended")
        data = await self._reader.read(self.chunk)
        if not data:
            self._ended = True
            return Exited(0)
        return Stdout(data)

    async def aclose(self) -> None:
        self._writer.close()
        if self._agent_task is not None:
            self._agent_task.cancel()
        self._server.close()
        await self._server.wait_closed()


class sandboxes:  # lower case: it stands for the function open_sandbox
    """Stands for open_sandbox(settings, agent, session_id): a LoopbackSandbox of agent_factory(session_id), with each
    opened (agent, session_id) recorded in `opened`."""

    def __init__(self, agent_factory: Callable[[Any], Agent], *, chunk: int = 65536) -> None:
        self.agent_factory = agent_factory
        self.chunk = chunk
        self.opened: list[tuple[str, Any]] = []

    @asynccontextmanager
    async def __call__(self, settings: Any, agent: str, session_id: Any) -> AsyncIterator[LoopbackSandbox]:
        self.opened.append((agent, session_id))
        sandbox = await LoopbackSandbox(self.agent_factory(session_id), chunk=self.chunk).open()
        try:
            yield sandbox
        finally:
            await sandbox.aclose()


def refusing(reason: str) -> Callable[..., Any]:
    """Stands for open_sandbox() when the launcher refuses with `reason`."""

    @asynccontextmanager
    async def refuse(settings: Any, agent: str, session_id: Any) -> AsyncIterator[LoopbackSandbox]:
        raise SandboxRefused(reason)
        yield

    return refuse


PERMISSION_OPTIONS = [
    PermissionOption(option_id="no", name="Reject", kind="reject_once"),
    PermissionOption(option_id="always", name="Always", kind="allow_always"),
    PermissionOption(option_id="once", name="Once", kind="allow_once"),
]


class ScriptedAgent(Agent):
    """An ACP agent that records what the client offered and, on each prompt, plays `script`: ("say", text),
    ("tool", id, name, input), ("ask", id) (a permission prompt; the outcome is recorded), ("done", id, output, failed),
    ("shown", id, text) (a completed call with no raw output, whose content is an image, then the text),
    ("huge", n_bytes) (one message chunk that size), ("exit",) (closes its side), ("sleep", s). Then it returns
    `stop_reason`."""

    def __init__(
        self,
        script: list[tuple] = (),
        *,
        stop_reason: str = "end_turn",
        http_mcp: bool = True,
        system_prompt: bool = True,
        start_delay: float = 0,
    ) -> None:
        self.script = list(script)
        self.stop_reason = stop_reason
        self.http_mcp = http_mcp
        self.offers_system_prompt = system_prompt
        self.start_delay = start_delay
        self.writer: asyncio.StreamWriter | None = None
        self.client_capabilities = None
        self.mcp_servers = None
        self.system_prompt = None
        self.prompts: list[str] = []
        self.outcomes: list[Any] = []

    def on_connect(self, conn) -> None:
        self.conn = conn

    async def initialize(self, protocol_version: int, client_capabilities=None, client_info=None, **kwargs):
        self.client_capabilities = client_capabilities
        await asyncio.sleep(self.start_delay)
        system_prompt = SessionSystemPromptCapabilities() if self.offers_system_prompt else None
        capabilities = AgentCapabilities(
            mcp_capabilities=McpCapabilities(http=self.http_mcp),
            session_capabilities=SessionCapabilities(system_prompt=system_prompt),
        )
        return InitializeResponse(protocol_version=PROTOCOL_VERSION, agent_capabilities=capabilities)

    async def new_session(self, cwd: str, mcp_servers=None, system_prompt=None, **kwargs):
        self.mcp_servers = mcp_servers
        self.system_prompt = system_prompt
        return NewSessionResponse(session_id="scripted")

    async def prompt(self, prompt, session_id: str, **kwargs):
        self.prompts.append("".join(block.text for block in prompt if isinstance(block, TextContentBlock)))
        for action in self.script:
            await self._play(session_id, *action)
        return PromptResponse(stop_reason=self.stop_reason)

    async def _play(self, session_id: str, kind: str, *args) -> None:
        if kind == "say":
            await self._say(session_id, args[0])
        elif kind == "huge":
            await self._say(session_id, "x" * args[0])
        elif kind == "tool":
            call_id, name, raw_input = args
            start = ToolCallStart(
                session_update="tool_call", tool_call_id=call_id, title=name, status="pending", raw_input=raw_input
            )
            await self.conn.session_update(session_id=session_id, update=start)
        elif kind == "ask":
            response = await self.conn.request_permission(
                session_id=session_id, tool_call=ToolCallUpdate(tool_call_id=args[0]), options=PERMISSION_OPTIONS
            )
            outcome = response.outcome
            self.outcomes.append(outcome.option_id if isinstance(outcome, AllowedOutcome) else outcome.outcome)
        elif kind == "done":
            call_id, output, failed = args
            content = [ContentToolCallContent(type="content", content=TextContentBlock(type="text", text=str(output)))]
            update = ToolCallProgress(
                session_update="tool_call_update",
                tool_call_id=call_id,
                status="failed" if failed else "completed",
                raw_output=output,
                content=content,
            )
            await self.conn.session_update(session_id=session_id, update=update)
        elif kind == "shown":
            call_id, text = args
            image = ImageContentBlock(type="image", data="iVBORw0KGgo=", mime_type="image/png")
            content = [
                ContentToolCallContent(type="content", content=image),
                ContentToolCallContent(type="content", content=TextContentBlock(type="text", text=text)),
            ]
            update = ToolCallProgress(
                session_update="tool_call_update", tool_call_id=call_id, status="completed", content=content
            )
            await self.conn.session_update(session_id=session_id, update=update)
        elif kind == "exit":
            self.writer.close()
            await asyncio.Event().wait()  # the client sees the end, never an answer
        elif kind == "sleep":
            await asyncio.sleep(args[0])

    async def _say(self, session_id: str, text: str) -> None:
        content = TextContentBlock(type="text", text=text)
        chunk = AgentMessageChunk(session_update="agent_message_chunk", content=content)
        await self.conn.session_update(session_id=session_id, update=chunk)
