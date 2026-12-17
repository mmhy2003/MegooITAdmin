"""The worker's ACP client: it speaks ACP with an agent running in a sandbox, over the sandbox's stdin and stdout.

The only module of the app that imports the ACP SDK. Messages go one JSON object a line; stdout comes in chunks of any
size, so the chunks are joined into lines of at most 4 MiB. The agent's stderr is dropped. The client offers the agent
no filesystem and no terminal, and gives it one MCP server: the gateway, with the session token. Every permission
prompt is answered here with its "allow once" option (else "allow always", else cancelled), and never stored or shown:
the gateway's approval of each command is the control, not the agent's prompt. The agent's message pieces and tool
calls reach the driver as acp_events updates; its thoughts, plans and every other update are dropped. A tool call is
reported under the gateway's name and arguments when it stands for a gateway tool (acp_names), else as the agent named
it. An agent must say in initialize that it takes an HTTP MCP server, unless the caller trusts it to (http_mcp_unsaid).

An agent that exits, sends a line that is not a JSON object or is over 4 MiB, or does not start in time fails with a
reason: AgentFailed. Nothing here logs a message, the session token or the instructions."""

import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Any, Protocol

from acp import PROTOCOL_VERSION, connect_to_agent
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    ClientCapabilities,
    ContentToolCallContent,
    DeniedOutcome,
    FileSystemCapabilities,
    HttpHeader,
    HttpMcpServer,
    PermissionOption,
    RequestPermissionResponse,
    SystemPrompt,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)

from app.agents import acp_names
from app.agents.acp_events import MessagePiece, ToolFinished, ToolReported, Update
from app.agents.sandbox_client import Exited, Frame, Stdout

START_TIMEOUT = 60.0  # seconds, for initialize and session/new together
MAX_LINE = 4 * 1024 * 1024
SERVER_NAME = "megooitadmin"
WORKSPACE = "/workspace"
ALLOWED_KINDS = ("allow_once", "allow_always")  # in the order they are chosen


class SandboxLike(Protocol):
    async def write(self, data: bytes) -> None: ...

    async def read(self) -> Frame: ...


class AgentFailed(Exception):
    """The agent cannot go on: agent_exited, agent_protocol, agent_too_slow or agent_no_http_mcp."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Transport:
    """The SDK's message-level transport over a sandbox. When the stream ends, `failure` says why and `ended` is set."""

    def __init__(self, sandbox: SandboxLike) -> None:
        self._sandbox = sandbox
        self._buffer = b""
        self.failure: str | None = None
        self.exit_code: int | None = None
        self.ended = asyncio.Event()

    async def send(self, message: dict[str, Any]) -> None:
        await self._sandbox.write(json.dumps(message, separators=(",", ":")).encode() + b"\n")

    async def receive(self) -> dict[str, Any] | None:
        while self.failure is None:
            if b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                if len(line) > MAX_LINE:
                    self._end("agent_protocol")
                elif line.strip():
                    message = self._decode(line)
                    if message is not None:
                        return message
                continue
            if len(self._buffer) > MAX_LINE:
                self._end("agent_protocol")
                break
            try:
                frame = await self._sandbox.read()
            except EOFError:
                self._end("agent_exited")
                break
            if isinstance(frame, Stdout):
                self._buffer += frame.data
            elif isinstance(frame, Exited):
                self.exit_code = frame.code
                self._end("agent_exited")
            # Stderr is dropped.
        return None

    async def close(self) -> None:
        pass

    def _decode(self, line: bytes) -> dict[str, Any] | None:
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            self._end("agent_protocol")
            return None
        return message

    def _end(self, failure: str) -> None:
        if self.failure is None:
            self.failure = failure
        self.ended.set()


def _text_of(content: list | None) -> str:
    """The text blocks of a tool call's content, joined; images, audio and resources are skipped."""
    blocks = [item.content for item in content or () if isinstance(item, ContentToolCallContent)]
    return "\n".join(block.text for block in blocks if isinstance(block, TextContentBlock))


def _reported(update: ToolCallStart | ToolCallProgress) -> ToolReported:
    """The tool call as the gateway knows it, when it stands for a gateway tool."""
    tool, arguments = acp_names.gateway_call(update.name or update.title, update.raw_input)
    return ToolReported(update.tool_call_id, tool, arguments)


class _Client:
    """The SDK's client side: permission prompts and session updates. No filesystem or terminal method exists here,
    so the SDK answers any such request as an unknown method."""

    def __init__(self, on_update: Callable[[Update], None]) -> None:
        self._on_update = on_update

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[PermissionOption], **kwargs: Any
    ) -> RequestPermissionResponse:
        for kind in ALLOWED_KINDS:
            for option in options:
                if option.kind == kind:
                    allowed = AllowedOutcome(outcome="selected", option_id=option.option_id)
                    return RequestPermissionResponse(outcome=allowed)
        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        # The SDK runs each notification in its own task. Updates reach on_update in the order they came, and all of
        # them before prompt() returns, only because nothing here awaits: keep it so.
        if isinstance(update, AgentMessageChunk):
            if isinstance(update.content, TextContentBlock):
                self._on_update(MessagePiece(update.content.text))
        elif isinstance(update, ToolCallStart):
            self._on_update(_reported(update))
        elif isinstance(update, ToolCallProgress):
            if update.name or update.title or update.raw_input is not None:
                self._on_update(_reported(update))
            if update.status in ("completed", "failed"):
                output = update.raw_output if update.raw_output is not None else _text_of(update.content)
                self._on_update(ToolFinished(update.tool_call_id, update.status == "failed", output))


class AcpClient:
    def __init__(self, sandbox: SandboxLike, on_update: Callable[[Update], None]) -> None:
        self._transport = _Transport(sandbox)
        self._connection = connect_to_agent(_Client(on_update), self._transport)
        self._session_id: str | None = None

    @property
    def exit_code(self) -> int | None:
        return self._transport.exit_code

    async def start(
        self,
        mcp_url: str,
        session_token: str,
        instructions: str,
        *,
        http_mcp_unsaid: bool = False,
        timeout: float | None = None,
    ) -> bool:
        """initialize, then session/new with the gateway as the one MCP server, within `timeout` seconds
        (START_TIMEOUT if None) or agent_too_slow. Gives whether the instructions went as the ACP session's system
        prompt, which happens only when the agent says it takes one. An agent that does not say it takes an HTTP MCP
        server fails agent_no_http_mcp, unless `http_mcp_unsaid` trusts it to."""
        capabilities = ClientCapabilities(
            fs=FileSystemCapabilities(read_text_file=False, write_text_file=False), terminal=False
        )
        gateway = HttpMcpServer(
            type="http",
            name=SERVER_NAME,
            url=mcp_url,
            headers=[HttpHeader(name="Authorization", value=f"Bearer {session_token}")],
        )
        try:
            async with asyncio.timeout(START_TIMEOUT if timeout is None else timeout):
                answer = await self._call(
                    self._connection.initialize(protocol_version=PROTOCOL_VERSION, client_capabilities=capabilities)
                )
                agent = answer.agent_capabilities
                mcp = agent.mcp_capabilities if agent else None
                if not (mcp and mcp.http) and not http_mcp_unsaid:
                    raise AgentFailed("agent_no_http_mcp")
                sessions = agent.session_capabilities
                takes_system_prompt = bool(sessions and sessions.system_prompt is not None)
                system_prompt = (
                    SystemPrompt(mode="append", content=[TextContentBlock(type="text", text=instructions)])
                    if takes_system_prompt
                    else None
                )
                session = await self._call(
                    self._connection.new_session(cwd=WORKSPACE, mcp_servers=[gateway], system_prompt=system_prompt)
                )
        except TimeoutError:
            raise AgentFailed("agent_too_slow") from None
        self._session_id = session.session_id
        return takes_system_prompt

    async def prompt(self, text: str) -> str:
        """session/prompt with the text; gives the stop reason: end_turn, max_tokens, max_turn_requests, refusal or
        cancelled."""
        answer = await self._call(
            self._connection.prompt(session_id=self._session_id, prompt=[TextContentBlock(type="text", text=text)])
        )
        return answer.stop_reason

    async def close(self) -> None:
        try:
            await self._connection.close()
        except Exception:  # closing never raises
            pass

    async def _call(self, call: Coroutine[Any, Any, Any]) -> Any:
        """The SDK call's answer, unless the stream ends first: then the reason it ended. Any other SDK error is
        agent_protocol."""
        task = asyncio.ensure_future(call)
        ended = asyncio.ensure_future(self._transport.ended.wait())
        try:
            await asyncio.wait((task, ended), return_when=asyncio.FIRST_COMPLETED)
        finally:
            ended.cancel()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if not task.done() or task.cancelled() or task.exception() is not None:
            raise AgentFailed(self._transport.failure or "agent_protocol")
        return task.result()
