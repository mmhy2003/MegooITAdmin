"""The tool-name rule: an ACP agent reports a call of a gateway tool under a name of its own (Claude Code
"megooitadmin: run_command", omp "mcp__megooitadmin_run_command", Hermes
"mcp__editor_megooitadmin_1a2b3c4d__run_command: uptime") or, as Codex does, as an input that wraps the call. This
gives the gateway's tool and its arguments back, so a tool row carries the gateway's name and links to its record.
Anything else stays as the agent reported it. Pure."""

from typing import Any

SERVER = "megooitadmin"  # the gateway's name in session/new (acp_client.SERVER_NAME)
# The gateway's tools an agent may call (app.gateway.tools.TOOLS and WRITE_UP_TOOLS); a test keeps them equal.
GATEWAY_TOOLS = frozenset(
    {"list_servers", "get_server", "query_metrics", "list_secrets", "run_command", "read_file", "write_file",
     "read_logs", "list_processes", "kb_search", "kb_read", "kb_write", "resolution_worked"}
)


def gateway_tool(name: str | None) -> str | None:
    """The gateway tool a reported name stands for: the name, or its shortest part before a ": " (Claude Code's
    ": preview", Hermes's ": <command>"), that holds SERVER and ends with a gateway tool's name that starts it or
    follows a character other than a letter or digit."""
    if not name:
        return None
    parts = name.split(": ")
    for end in range(1, len(parts) + 1):
        head = ": ".join(parts[:end]).strip()
        if SERVER not in head:
            continue
        for tool in sorted(GATEWAY_TOOLS, key=len, reverse=True):
            if head.endswith(tool):
                before = head[: -len(tool)]
                if not before or not before[-1].isalnum():
                    return tool
    return None


def gateway_call(name: str | None, arguments: Any) -> tuple[str | None, Any]:
    """(tool, arguments) as the gateway knows them, or (name, arguments) unchanged."""
    if (
        isinstance(arguments, dict)
        and SERVER in str(arguments.get("server", ""))
        and arguments.get("tool") in GATEWAY_TOOLS
    ):
        return arguments["tool"], arguments.get("arguments")
    tool = gateway_tool(name)
    return (tool, arguments) if tool is not None else (name, arguments)
