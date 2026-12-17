"""The ACP client against a scripted agent run in-process over a loopback sandbox: it offers no filesystem and no
terminal, gives the agent only the gateway with the session token, passes the instructions as the system prompt when
the agent takes one, allows every permission prompt once, turns session updates into pieces and tool reports, reads
lines across chunks, and fails with a reason when the agent is too slow, exits, or breaks the protocol."""

import re
from pathlib import Path

import pytest
from acp_helpers import LoopbackSandbox, ScriptedAgent

from app.agents import acp_client
from app.agents.acp_client import AcpClient, AgentFailed
from app.agents.acp_events import MessagePiece, ToolFinished, ToolReported
from app.agents.sandbox_client import Stderr

MCP_URL = "http://gateway-sandbox:8200/mcp"
APP = Path(__file__).resolve().parents[2] / "app"


async def _run(agent: ScriptedAgent, text: str = "hello", *, chunk: int = 65536, instructions: str = "rules"):
    """Starts the client with the agent, sends one prompt, and gives (the stop reason, the updates, the client)."""
    updates: list = []
    sandbox = await LoopbackSandbox(agent, chunk=chunk).open()
    client = AcpClient(sandbox, updates.append)
    try:
        await client.start(MCP_URL, "tok", instructions)
        return await client.prompt(text), updates, client
    finally:
        await client.close()
        await sandbox.aclose()


async def test_no_filesystem_or_terminal_is_offered():
    agent = ScriptedAgent()
    await _run(agent)
    capabilities = agent.client_capabilities
    assert capabilities.fs.read_text_file is False
    assert capabilities.fs.write_text_file is False
    assert capabilities.terminal is False


async def test_the_gateway_is_the_one_http_mcp_server_with_the_token():
    agent = ScriptedAgent()
    await _run(agent)
    [server] = agent.mcp_servers
    assert (server.type, server.name, server.url) == ("http", "megooitadmin", MCP_URL)
    assert [(header.name, header.value) for header in server.headers] == [("Authorization", "Bearer tok")]


async def test_the_instructions_go_as_the_system_prompt_when_offered():
    agent = ScriptedAgent()
    sandbox = await LoopbackSandbox(agent).open()
    client = AcpClient(sandbox, lambda update: None)
    try:
        assert await client.start(MCP_URL, "tok", "the rules") is True
    finally:
        await client.close()
        await sandbox.aclose()
    assert agent.system_prompt.mode == "append"
    assert [block.text for block in agent.system_prompt.content] == ["the rules"]


async def test_otherwise_start_says_they_were_not_taken():
    agent = ScriptedAgent(system_prompt=False)
    sandbox = await LoopbackSandbox(agent).open()
    client = AcpClient(sandbox, lambda update: None)
    try:
        assert await client.start(MCP_URL, "tok", "the rules") is False
    finally:
        await client.close()
        await sandbox.aclose()
    assert agent.system_prompt is None


async def test_an_agent_without_http_mcp_fails_agent_no_http_mcp():
    agent = ScriptedAgent(http_mcp=False)
    with pytest.raises(AgentFailed) as failed:
        await _run(agent)
    assert failed.value.reason == "agent_no_http_mcp"
    assert agent.mcp_servers is None


async def test_an_agent_marked_http_mcp_unsaid_starts_without_the_line():
    agent = ScriptedAgent(http_mcp=False)
    sandbox = await LoopbackSandbox(agent).open()
    client = AcpClient(sandbox, lambda update: None)
    try:
        await client.start(MCP_URL, "tok", "rules", http_mcp_unsaid=True)
    finally:
        await client.close()
        await sandbox.aclose()
    [server] = agent.mcp_servers
    assert (server.type, server.name, server.url) == ("http", "megooitadmin", MCP_URL)


async def test_a_slow_start_fails_agent_too_slow(monkeypatch):
    monkeypatch.setattr(acp_client, "START_TIMEOUT", 0.2)
    with pytest.raises(AgentFailed) as failed:
        await _run(ScriptedAgent(start_delay=1))
    assert failed.value.reason == "agent_too_slow"


async def test_a_start_time_given_by_the_caller_bounds_the_start():
    agent = ScriptedAgent(start_delay=1)
    sandbox = await LoopbackSandbox(agent).open()
    client = AcpClient(sandbox, lambda update: None)
    try:
        with pytest.raises(AgentFailed) as failed:
            await client.start(MCP_URL, "tok", "rules", timeout=0.2)
    finally:
        await client.close()
        await sandbox.aclose()
    assert failed.value.reason == "agent_too_slow"


async def test_every_permission_prompt_is_allowed_once():
    agent = ScriptedAgent([("tool", "c1", "run_command", {"command": "uptime"}), ("ask", "c1")])
    await _run(agent)
    assert agent.outcomes == ["once"]


async def test_updates_come_as_pieces_and_tool_reports():
    agent = ScriptedAgent(
        [
            ("say", "Looking."),
            ("tool", "c1", "list_servers", {"group": "web"}),
            ("done", "c1", {"servers": []}, False),
            ("say", "None."),
        ]
    )
    stop_reason, updates, _ = await _run(agent, "find servers")
    assert stop_reason == "end_turn"
    assert agent.prompts == ["find servers"]
    assert updates == [
        MessagePiece("Looking."),
        ToolReported("c1", "list_servers", {"group": "web"}),
        ToolFinished("c1", False, {"servers": []}),
        MessagePiece("None."),
    ]


async def test_tool_reports_carry_the_gateways_names():
    wrapped = {"server": "megooitadmin", "tool": "run_command", "arguments": {"command": "uptime"}}
    agent = ScriptedAgent(
        [
            ("tool", "c1", "megooitadmin: run_command", {"command": "df -h"}),
            ("tool", "c2", "Tool: megooitadmin/run_command", wrapped),
        ]
    )
    _, updates, _ = await _run(agent)
    assert updates == [
        ToolReported("c1", "run_command", {"command": "df -h"}),
        ToolReported("c2", "run_command", {"command": "uptime"}),
    ]


async def test_only_the_text_of_a_result_without_raw_output_is_taken():
    agent = ScriptedAgent([("tool", "c1", "read_logs", {}), ("shown", "c1", "the log")])
    _, updates, _ = await _run(agent)
    assert updates == [ToolReported("c1", "read_logs", {}), ToolFinished("c1", False, "the log")]


async def test_a_line_split_across_chunks_is_read_whole():
    agent = ScriptedAgent([("say", "a reply long enough to span many chunks")])
    stop_reason, updates, _ = await _run(agent, chunk=5)
    assert stop_reason == "end_turn"
    assert updates == [MessagePiece("a reply long enough to span many chunks")]


async def test_a_line_over_4_mib_fails_agent_protocol():
    agent = ScriptedAgent([("huge", 5 * 1024 * 1024)])
    with pytest.raises(AgentFailed) as failed:
        await _run(agent)
    assert failed.value.reason == "agent_protocol"


async def test_an_exit_mid_turn_fails_agent_exited_with_its_code():
    agent = ScriptedAgent([("say", "bye"), ("exit",)])
    updates: list = []
    sandbox = await LoopbackSandbox(agent).open()
    client = AcpClient(sandbox, updates.append)
    try:
        await client.start(MCP_URL, "tok", "rules")
        with pytest.raises(AgentFailed) as failed:
            await client.prompt("hello")
    finally:
        await client.close()
        await sandbox.aclose()
    assert failed.value.reason == "agent_exited"
    assert client.exit_code == 0
    assert updates == [MessagePiece("bye")]


class _StderrFirst:
    """A sandbox that gives one Stderr frame before the loopback's frames."""

    def __init__(self, sandbox: LoopbackSandbox) -> None:
        self.sandbox = sandbox
        self.first = True

    async def write(self, data: bytes) -> None:
        await self.sandbox.write(data)

    async def read(self):
        if self.first:
            self.first = False
            return Stderr("{not json\n")
        return await self.sandbox.read()


async def test_stderr_is_dropped():
    agent = ScriptedAgent([("say", "fine")])
    updates: list = []
    sandbox = await LoopbackSandbox(agent).open()
    client = AcpClient(_StderrFirst(sandbox), updates.append)
    try:
        await client.start(MCP_URL, "tok", "rules")
        assert await client.prompt("hello") == "end_turn"
    finally:
        await client.close()
        await sandbox.aclose()
    assert updates == [MessagePiece("fine")]


def test_only_acp_client_imports_the_sdk():
    importer = re.compile(r"^\s*(import acp\b|from acp\b)", re.MULTILINE)
    found = [path.relative_to(APP.parent).as_posix() for path in APP.rglob("*.py") if importer.search(path.read_text())]
    assert found == ["app/agents/acp_client.py"]
