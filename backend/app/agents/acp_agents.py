"""The ACP agents this repository builds an agent image for: for each name on the launcher's agent list, what the API
and the Settings dialog show of it, whether the worker trusts it to take an HTTP MCP server although its initialize does
not say so, and how long it may take to start when that is longer than the driver's start time. Pure: the API and the
worker read it, and a test keeps its names equal to the launcher's list and its versions equal to each image's pin."""

from dataclasses import dataclass

from app.relay.usage import ANTHROPIC_MESSAGES, OPENAI_CHAT, OPENAI_RESPONSES


@dataclass(frozen=True)
class AcpAgent:
    name: str  # on the launcher's agent list
    label: str
    api_family: str  # the relay's family (app.relay.usage)
    api_base_example: str
    version: str  # the pin: AGENT_VERSION in agents/<name>/Dockerfile
    http_mcp_unsaid: bool = False  # takes an HTTP MCP server without saying so in initialize
    # Seconds for initialize and session/new together, in place of the driver's: Hermes starts its gateway daemon in
    # each sandbox, which takes over a minute and a half on the sandbox's one CPU. None = the driver's.
    start_timeout: float | None = None


AGENTS: tuple[AcpAgent, ...] = (
    AcpAgent("claude-code", "Claude Code", ANTHROPIC_MESSAGES, "https://api.anthropic.com", "0.118.1"),
    AcpAgent("codex", "Codex", OPENAI_RESPONSES, "https://api.openai.com/v1", "2.16.1"),
    AcpAgent("omp", "omp", OPENAI_CHAT, "https://openrouter.ai/api/v1", "19.7.0"),
    AcpAgent(
        "hermes",
        "Hermes",
        OPENAI_CHAT,
        "https://openrouter.ai/api/v1",
        "1.0.6",
        http_mcp_unsaid=True,
        start_timeout=180.0,
    ),
)
_BY_NAME = {agent.name: agent for agent in AGENTS}


def entry(name: str | None) -> AcpAgent | None:
    return _BY_NAME.get(name or "")
