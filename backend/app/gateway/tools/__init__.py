"""The gateway's tools, by name."""

from app.gateway.dispatch import ToolSpec
from app.gateway.tools import commands, files, kb, logs, metrics, processes, secrets, servers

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
