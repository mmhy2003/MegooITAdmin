"""The ACP agent table: its names are the launcher's agent list, each image is named after its agent, each API family is
one the relay counts tokens from, only Hermes is trusted to take an HTTP MCP server without saying so, and only Hermes
gets longer than the driver's start time."""

from app.agents.acp_agents import AGENTS, entry
from app.launcher import agents as launcher
from app.relay.usage import ANTHROPIC_MESSAGES, OPENAI_CHAT, OPENAI_RESPONSES


def test_the_names_are_the_launchers_four_agents():
    assert [a.name for a in AGENTS] == list(launcher.AGENTS)
    assert list(launcher.AGENTS) == ["claude-code", "codex", "omp", "hermes"]


def test_each_image_is_named_after_its_agent():
    for name, image in launcher.AGENTS.items():
        assert image == f"megooitadmin-{name}-agent"


def test_each_api_family_is_one_the_relay_counts():
    assert {a.name: a.api_family for a in AGENTS} == {
        "claude-code": ANTHROPIC_MESSAGES,
        "codex": OPENAI_RESPONSES,
        "omp": OPENAI_CHAT,
        "hermes": OPENAI_CHAT,
    }


def test_only_hermes_is_trusted_with_http_mcp_unsaid():
    assert [a.name for a in AGENTS if a.http_mcp_unsaid] == ["hermes"]


def test_only_hermes_gets_its_own_start_time():
    assert {a.name: a.start_timeout for a in AGENTS if a.start_timeout is not None} == {"hermes": 180.0}


def test_entry_finds_a_name_and_nothing_else():
    assert entry("codex").label == "Codex"
    assert entry("hermes").version == "1.0.6"
    assert entry("test") is None
    assert entry("probe") is None
    assert entry("") is None
    assert entry(None) is None
