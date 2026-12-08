"""The gateway's tools, by name."""

from app.gateway.dispatch import ToolSpec
from app.gateway.tools import servers

TOOLS: dict[str, ToolSpec] = {spec.name: spec for spec in (servers.LIST_SERVERS, servers.GET_SERVER)}
