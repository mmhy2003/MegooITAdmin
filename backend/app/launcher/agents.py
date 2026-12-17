"""The agent list: the only agents the launcher starts, and the image of each. An image's name comes from this list,
its registry prefix and tag from the launcher's settings, so a sandbox only ever runs a pinned image."""

from app.core.config import LauncherSettings

# The four ACP agents of app/agents/acp_agents.py: "name": "image name without prefix or tag".
AGENTS: dict[str, str] = {
    "claude-code": "megooitadmin-claude-code-agent",
    "codex": "megooitadmin-codex-agent",
    "omp": "megooitadmin-omp-agent",
    "hermes": "megooitadmin-hermes-agent",
}

# The probe agent, for the checks only: it runs no model and answers what a sandbox can reach.
PROBE = ("probe", "megooitadmin-probe-agent")
# The test agent, for the checks only: a small ACP agent whose model is the checks' model stub.
TEST = ("test", "megooitadmin-test-agent")


def agent_list(settings: LauncherSettings) -> dict[str, str]:
    agents = dict(AGENTS)
    if settings.launcher_probe_agent:
        agents[PROBE[0]] = PROBE[1]
    if settings.launcher_test_agent:
        agents[TEST[0]] = TEST[1]
    return agents


def image_of(settings: LauncherSettings, agent: str) -> str | None:
    name = agent_list(settings).get(agent)
    if name is None:
        return None
    return f"{settings.launcher_image_prefix}{name}:{settings.launcher_image_tag}"
