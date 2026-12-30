"""The gateway's tools, by name, and which of them each purpose of a session token opens."""

from collections.abc import Mapping

from app.gateway.dispatch import ToolSpec
from app.gateway.tokens import Purpose
from app.gateway.tools import commands, files, kb, logs, metrics, processes, recall, secrets, servers

# The agent's, in its own turns.
TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        servers.LIST_SERVERS,
        servers.GET_SERVER,
        metrics.QUERY_METRICS,
        secrets.LIST_SECRETS,
        commands.RUN_COMMAND,
        files.READ_FILE,
        files.WRITE_FILE,
        logs.READ_LOGS,
        processes.LIST_PROCESSES,
        kb.KB_SEARCH,
        kb.KB_READ,
        kb.KB_WRITE,
    )
}

# The worker's own calls, which no agent may make.
PLATFORM_TOOLS: dict[str, ToolSpec] = {recall.RECALL.name: recall.RECALL}

# The agent's, during a write-up: the knowledge base only, whatever it tries.
WRITE_UP_TOOLS: dict[str, ToolSpec] = {
    spec.name: spec for spec in (kb.KB_SEARCH, kb.KB_READ, kb.KB_WRITE, kb.RESOLUTION_WORKED)
}

_BY_PURPOSE: dict[Purpose, dict[str, ToolSpec]] = {
    "agent": TOOLS,
    "platform": PLATFORM_TOOLS,
    "write_up": WRITE_UP_TOOLS,
}


def tools_for(purpose: Purpose) -> Mapping[str, ToolSpec]:
    return _BY_PURPOSE[purpose]
