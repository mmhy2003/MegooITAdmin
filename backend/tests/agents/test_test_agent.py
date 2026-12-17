"""The test agent of tools/sandbox/test-agent, run in-process over a loopback sandbox: its image pins the backend's
versions of the SDKs it uses, and it tours the gateway's tools through the relay and the model stub, reporting each
call and its result over ACP. The model stub's tour proposes uptime twice when the person asks for it twice."""

import importlib.util
import json
import re
import tomllib
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from acp_helpers import LoopbackSandbox
from agents_helpers import LIST_SERVERS, make_session
from conftest import owner_session
from gateway_helpers import TEST_KEY, gateway_with_executor, make_inventory, running
from model_stub import ModelStub, tour
from relay_helpers import KEY, relay_app
from sqlalchemy import func

from app.agents.acp_client import AcpClient
from app.agents.acp_events import ToolFinished, ToolReported
from app.agents.models import AgentProfile
from app.gateway import tokens as gateway_tokens
from app.relay import tokens as relay_tokens
from app.vault.sealing import seal_value

TEST_AGENT = Path(__file__).resolve().parents[3] / "tools/sandbox/test-agent"
LOCK = Path(__file__).resolve().parents[2] / "uv.lock"
PINNED = ("agent-client-protocol", "mcp", "httpx2")


def _load_agent():
    spec = importlib.util.spec_from_file_location("test_agent_image", TEST_AGENT / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_image_pins_the_backends_versions():
    dockerfile = (TEST_AGENT / "Dockerfile").read_text()
    [pip_line] = [line for line in dockerfile.splitlines() if "pip install" in line]
    in_image = dict(re.findall(r"([A-Za-z0-9_.-]+)==([^\s]+)", pip_line))
    locked = {package["name"]: package["version"] for package in tomllib.loads(LOCK.read_text())["package"]}
    assert set(in_image) == set(PINNED)
    assert in_image == {name: locked[name] for name in PINNED}


async def _acp_profile(api_base: str, key: str) -> UUID:
    """Inserts, as the owner, an ACP profile on the test agent at `api_base` with the provider key `key`."""
    profile_id = uuid4()
    async with owner_session() as session:
        session.add(
            AgentProfile(
                id=profile_id,
                name="test agent",
                backend="acp",
                launch_command="test",
                api_base=api_base,
                api_key=await seal_value(session, "agent-key", profile_id, key.encode()),
                key_changed_at=func.now(),
            )
        )
        await session.commit()
    return profile_id


async def test_the_agent_tours_the_gateway_through_the_model(
    clean_auth, vault_door, gateway_sessions, executor_sessions, relay_sessions
):
    inventory = await make_inventory()
    async with (
        ModelStub() as stub,
        gateway_with_executor(gateway_sessions, executor_sessions) as gateway_url,
        running(relay_app(relay_sessions, executor_sessions)) as relay_url,
    ):
        profile_id = await _acp_profile(stub.url, "sk-provider")
        session_id = await make_session(inventory.admin, profile_id, backend="acp")
        stub.script = [LIST_SERVERS, {"text": "Done."}]
        agent = _load_agent().TestAgent(relay_url, relay_tokens.make(KEY, session_id))
        updates: list = []
        sandbox = await LoopbackSandbox(agent).open()
        client = AcpClient(sandbox, updates.append)
        try:
            await client.start(gateway_url + "/mcp", gateway_tokens.make(TEST_KEY, session_id), "the rules")
            stop_reason = await client.prompt("Which servers are there?")
        finally:
            await client.close()
            await sandbox.aclose()

    assert stop_reason == "end_turn"
    [reported] = [update for update in updates if isinstance(update, ToolReported)]
    assert (reported.name, reported.arguments) == ("list_servers", {})
    [finished] = [update for update in updates if isinstance(update, ToolFinished)]
    assert finished.call_id == reported.call_id
    assert finished.failed is False
    assert [server["name"] for server in finished.output["servers"]] == ["web-1"]
    first = stub.requests[0]["body"]
    assert first["stream"] is True
    assert first["stream_options"]["include_usage"] is True
    assert first["messages"][0] == {"role": "system", "content": "the rules"}
    assert first["messages"][1] == {"role": "user", "content": "Which servers are there?"}
    assert "list_servers" in [tool["function"]["name"] for tool in first["tools"]]
    second = stub.requests[1]["body"]["messages"]
    assert second[-1]["role"] == "tool"
    assert second[-1]["content"].startswith('<tool-data tool="list_servers">\n')


LISTED = '<tool-data tool="list_servers">\n' + json.dumps({"servers": [{"name": "app-1"}]}) + "\n</tool-data>"
RAN = '<tool-data tool="run_command">\n{"state": "run"}\n</tool-data>'


def _messages(user: str, *tools: str) -> list[dict]:
    return [{"role": "user", "content": user}] + [{"role": "tool", "content": content} for content in tools]


@pytest.mark.parametrize(
    ("user", "tools", "again"),
    [
        ("Run uptime twice.", (LISTED, RAN), True),
        ("Run uptime twice.", (LISTED, RAN, RAN), False),
        ("Run uptime.", (LISTED, RAN), False),
    ],
)
def test_the_tour_proposes_twice_when_asked(user, tools, again):
    reply = tour(_messages(user, *tools))
    if again:
        [call] = reply["tool_calls"]
        assert call["name"] == "run_command"
        assert (call["arguments"]["servers"], call["arguments"]["command"]) == (["app-1"], "uptime")
    else:
        assert reply == {"text": "uptime ran."}
