"""The gateway's tools, by name."""

from app.gateway.dispatch import ToolSpec
from app.gateway.tools import commands, metrics, secrets, servers

TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        servers.LIST_SERVERS,
        servers.GET_SERVER,
        metrics.QUERY_METRICS,
        secrets.LIST_SECRETS,
        commands.RUN_COMMAND,
    )
}
