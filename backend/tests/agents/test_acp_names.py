"""The tool-name rule: each ACP agent's name for a gateway tool maps to the gateway's, Codex's wrapped input is
unwrapped, and a built-in tool or an unknown name is left as the agent reported it."""

import pytest

from app.agents.acp_names import GATEWAY_TOOLS, gateway_call, gateway_tool
from app.gateway.tools import TOOLS, WRITE_UP_TOOLS


def test_gateway_tools_are_the_gateways():
    assert GATEWAY_TOOLS == set(TOOLS) | set(WRITE_UP_TOOLS)


@pytest.mark.parametrize(
    ("name", "tool"),
    [
        ("megooitadmin: run_command", "run_command"),
        ("mcp__megooitadmin__list_servers", "list_servers"),
        ("mcp__megooitadmin_run_command", "run_command"),
        ("editor_megooitadmin_1a2b3c4d_get_server", "get_server"),
        ("megooitadmin: write_file: preview", "write_file"),
        ("mcp__editor_megooitadmin_7f920f54__run_command: uptime", "run_command"),
        ("mcp__editor_megooitadmin_7f920f54__run_command: cat /tmp/x: list_servers", "run_command"),
    ],
)
def test_each_agents_name_maps_to_the_gateway_tool(name, tool):
    assert gateway_tool(name) == tool
    assert gateway_call(name, {"server_id": 1}) == (tool, {"server_id": 1})


def test_codexs_wrapped_input_is_unwrapped():
    wrapped = {"server": "megooitadmin", "tool": "run_command", "arguments": {"command": "uptime"}}
    assert gateway_call("Tool: megooitadmin/run_command", wrapped) == ("run_command", {"command": "uptime"})


@pytest.mark.parametrize(
    ("name", "arguments"),
    [("Bash", {"command": "ls"}), ("Read /etc/hosts", None), ("megooitadmin_unknown_tool", {})],
)
def test_a_built_in_tool_is_left_alone(name, arguments):
    assert gateway_call(name, arguments) == (name, arguments)


def test_a_tool_name_glued_to_the_server_maps_to_nothing():
    assert gateway_tool("megooitadminrun_command") is None
