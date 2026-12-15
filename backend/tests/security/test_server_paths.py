"""Every path to a managed server, declared (PRD §6.6, §8): an agent's path is gated by an approval or an allowlist
entry; a person's path (terminal, Files panel, process manager, Test connection, desktop) is attributed and audited
instead; the collector and the logs worker read for the platform. A new caller fails here until someone declares what
it is. Phase 7 adds playbook runs and jobs, as gated, with their cases in the approval-bypass suite."""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
KINDS = {"gated", "person", "platform_read", "fixed_check"}
PATHS: dict[str, tuple[str, str]] = {
    "executor/service.py": ("gated", "runs an execution on its approval or allowlist entry, for an agent's tool call"),
    "executor/vault_door.py": ("fixed_check", "Test connection's command-account check: only `sudo -n true`"),
    "inventory/connection.py": ("person", "Test connection, by a person who manages the server"),
    "remote/terminal.py": ("person", "a person's terminal and its Files panel"),
    "processes/actions.py": ("person", "the process manager's actions on a process"),
    "processes/workload_actions.py": ("person", "the process manager's unit and container actions"),
    "desktop/socket.py": ("person", "a person's desktop, through guacd"),
    "collector/stream.py": ("platform_read", "the collector's samples"),
    "logs/worker/links.py": ("platform_read", "the logs worker's log sources"),
}
DOOR_CALLERS = {"gateway/main.py", "gateway/dispatch.py", "gateway/proposals.py"}
DOOR_MODULE = "app.gateway.executor_door"


def opens_a_connection(source: str) -> bool:
    """Whether the source calls open_connection (app.inventory.connection's, or guac.open_connection): any call named
    open_connection, but asyncio's."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "open_connection":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "open_connection":
            if not (isinstance(func.value, ast.Name) and func.value.id == "asyncio"):
                return True
    return False


def imports_the_door(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and (
            node.module == DOOR_MODULE
            or (node.module == "app.gateway" and any(a.name == "executor_door" for a in node.names))
        ):
            return True
        if isinstance(node, ast.Import) and any(a.name == DOOR_MODULE for a in node.names):
            return True
    return False


def _modules(check) -> set[str]:
    return {str(p.relative_to(APP)) for p in APP.rglob("*.py") if check(p.read_text())}


def test_every_path_to_a_server_is_declared():
    assert _modules(opens_a_connection) == set(PATHS)


def test_only_the_executor_is_gated():
    assert [m for m, (kind, _) in PATHS.items() if kind == "gated"] == ["executor/service.py"]


def test_every_kind_is_known_and_has_a_reason():
    for module, (kind, reason) in PATHS.items():
        assert kind in KINDS, module
        assert reason.strip(), module


def test_only_the_doors_client_and_route_name_its_path():
    # The design names only the client; executor/main.py is the route itself.
    assert _modules(lambda source: "/internal/executions" in source) == {
        "gateway/executor_door.py",
        "executor/main.py",
    }


def test_only_the_declared_modules_import_the_doors_client():
    assert _modules(imports_the_door) == DOOR_CALLERS


def test_the_scan_finds_a_call_in_a_sample():
    assert opens_a_connection(
        "from app.inventory.connection import open_connection\n"
        "async def f(s):\n"
        "    async with open_connection(s, actor=None, source=None) as c:\n"
        "        pass\n"
    )
    assert opens_a_connection("async def f():\n    await guac.open_connection('h', 1)\n")
    assert not opens_a_connection("import asyncio\nasync def f():\n    await asyncio.open_connection('h', 1)\n")
    assert imports_the_door("from app.gateway.executor_door import ExecutorDoor\n")
    assert not imports_the_door("from app.gateway.dispatch import dispatch\n")
