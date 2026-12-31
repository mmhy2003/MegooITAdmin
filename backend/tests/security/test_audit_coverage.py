"""Every state-changing route declares the audit events it records, so the guard can roll back one that does not. The
events that no route records are named with the test that covers each."""

import ast
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI, WebSocket
from gateway_helpers import gateway_settings
from launcher_helpers import FakeRuntime, launcher_settings
from relay_helpers import KEY
from routes import api_routes, declared_actions, unaudited_routes, unknown_routes
from starlette.routing import Route, WebSocketRoute
from test_socket_coverage import SOCKETS
from vault_door_helpers import vault_settings

from app.agents import actions as agent_actions
from app.audit import audited
from app.core.config import get_settings
from app.executor.main import create_app as create_executor_app
from app.executor.vault_door import create_vault_app
from app.gateway.main import create_app as create_gateway_app
from app.kb import actions as kb_actions
from app.launcher.door import create_app as create_launcher_app
from app.main import create_app
from app.relay.main import create_app as create_relay_app
from app.relay.upstream import UpstreamGuard
from app.search import actions as search_actions
from app.vault.crypto import generate_master_key

# A POST, PUT, PATCH or DELETE route that needs no audit event, with the reason. Adding one is a visible
# change to the security suite.
EXEMPT: dict[str, str] = {
    "POST /api/auth/invite/check": "it only reads; POST keeps the token out of addresses and logs",
    "POST /api/alerts/seen": "it moves the person's own read mark, which is not a change of the platform",
    "POST /api/proposals/{proposal_id}/viewed": (
        "it records approval.viewed itself, once; a repeat rightly records nothing"
    ),
}

TESTS = Path(__file__).resolve().parents[1]
# An action that the worker, the gateway, the indexer or a loop of the backend records in its own transaction, so that
# no route declares it, with the test that reads the event back from the audit log.
WITHOUT_A_ROUTE: dict[str, tuple[str, str]] = {
    agent_actions.AGENT_SESSION_WRITE_UP_ENDED: (
        "agents/test_write_ups.py", "test_a_write_up_writes_a_resolution_and_reports_it_worked",
    ),
    kb_actions.KB_ENTRY_WORKED: ("gateway/test_resolution_worked.py", "test_no_event_holds_the_evidence"),
    kb_actions.KB_ENTRY_FACTS_CHANGED: (
        "kb/test_facts.py", "test_a_monitored_server_gets_a_profile_with_facts_and_empty_notes",
    ),
    search_actions.SEARCH_REINDEXED: (
        "indexer/test_rebuild.py", "test_a_rebuild_is_audited_with_its_cause_counts_and_result",
    ),
}


def test_every_state_changing_route_declares_its_audit_actions():
    missing = unaudited_routes(create_app(), EXEMPT)
    assert missing == [], (
        f"{', '.join(missing)} change state but declare no audit event: add dependencies=[audited('…')] "
        "to the route and call record() in its handler"
    )


def test_the_app_has_no_route_the_check_does_not_understand():
    unknown = unknown_routes(create_app(), SOCKETS)
    assert unknown == [], (
        f"{', '.join(unknown)}: the audit guard covers HTTP routes only. Pin a WebSocket route in SOCKETS of "
        "test_socket_coverage.py, and extend this check before adding a mount"
    )


def test_the_executor_app_has_exactly_its_two_routes():
    # The executor writes its own events in its own transactions, so audited() does not apply: this pins its routes.
    app = create_executor_app(private_half=generate_master_key())
    routes = {f"{method} {route.path}" for route in api_routes(app) for method in route.methods}
    assert routes == {"POST /internal/executions", "GET /internal/health"}


def test_the_gateway_app_has_exactly_its_two_routes():
    # The gateway writes its own events in its own transactions, so audited() does not apply: this pins its routes.
    # FastAPI adds HEAD to each GET route; it is left out.
    app = create_gateway_app(gateway_settings())
    routes = {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, Route)
        for method in route.methods
        if method != "HEAD"
    }
    assert routes == {"POST /mcp", "GET /health"}


def test_the_relay_app_has_exactly_its_routes():
    # The relay writes its own events in its own transactions, so audited() does not apply: this pins its routes.
    # The catch-all is a raw ASGI endpoint: Starlette gives it no methods, so it takes every one.
    settings = get_settings().model_copy(update={"relay_session_key": KEY})
    app = create_relay_app(settings, guard=UpstreamGuard([]))
    routes = {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, Route)
        for method in (route.methods or {"*"})
        if method != "HEAD"
    }
    assert routes == {"GET /health", "* /{path:path}"}


def test_the_launcher_app_has_exactly_its_routes():
    # The launcher has no database and records no event: this pins its routes. FastAPI adds HEAD to each GET route.
    app = create_launcher_app(launcher_settings(), FakeRuntime(), "megooitadmin", "megooitadmin_sandbox")
    routes = {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, Route)
        for method in route.methods
        if method != "HEAD"
    }
    sockets = {f"WS {route.path}" for route in app.routes if isinstance(route, WebSocketRoute)}
    assert routes | sockets == {"GET /health", "WS /sandbox"}


def test_the_vault_door_has_exactly_its_thirteen_routes():
    # The vault door writes its own events and openings in its own transactions: this pins its routes.
    app = create_vault_app(vault_settings(), private_half=generate_master_key())
    routes = {f"{method} {route.path}" for route in api_routes(app) for method in route.methods}
    assert routes == {
        "POST /internal/openings/ssh-key",
        "POST /internal/openings/desktop-password",
        "POST /internal/openings/channel-secret",
        "POST /internal/openings/email-password",
        "POST /internal/openings/recording-key",
        "POST /internal/openings/totp-check",
        "POST /internal/openings/model-key",
        "POST /internal/openings/embedding-key",
        "POST /internal/openings/agent-key",
        "POST /internal/command-account-check",
        "POST /internal/redactions",
        "POST /internal/signatures/audit-export",
        "GET /internal/health",
    }


def test_the_execution_door_has_no_opening_route():
    app = create_executor_app(private_half=generate_master_key())
    assert not [route.path for route in api_routes(app) if route.path.startswith("/internal/openings")]


def test_exempt_lists_only_real_routes():
    real = {f"{method} {route.path}" for route in api_routes(create_app()) for method in route.methods}
    assert set(EXEMPT) <= real, f"EXEMPT names routes the app does not have: {sorted(set(EXEMPT) - real)}"


def test_the_desktop_account_and_drive_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    accounts = "/api/servers/{server_id}/desktop-accounts"
    assert declared[("POST", accounts)] == {"server.desktop_account_added"}
    assert declared[("PATCH", f"{accounts}/{{account_id}}")] == {"server.desktop_account_changed"}
    assert declared[("DELETE", f"{accounts}/{{account_id}}")] == {"server.desktop_account_removed"}
    assert declared[("PUT", "/api/remote-sessions/{session_id}/drive/content")] == {"drive.uploaded"}


def test_the_audit_export_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("POST", "/api/audit/exports")] == {"audit.exported"}
    assert declared[("POST", "/api/audit/exports/verify")] == {"audit.export_verified"}


def test_the_secret_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("POST", "/api/secrets")] == {"secret.created"}
    assert declared[("PATCH", "/api/secrets/{secret_id}")] == {"secret.changed"}
    assert declared[("PUT", "/api/secrets/{secret_id}/value")] == {"secret.rotated"}
    assert declared[("PUT", "/api/secrets/{secret_id}/servers")] == {"secret.grants_changed"}
    assert declared[("GET", "/api/secrets/{secret_id}/usage")] == set()
    assert declared[("DELETE", "/api/secrets/{secret_id}")] == {"secret.deleted"}


def test_the_decision_model_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("GET", "/api/decision-model")] == set()
    assert declared[("PUT", "/api/decision-model")] == {"decision_model.changed"}
    assert declared[("POST", "/api/decision-model/test")] == {"decision_model.tested"}


def test_the_embedding_model_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("GET", "/api/embedding-model")] == set()
    assert declared[("PUT", "/api/embedding-model")] == {"embedding_model.changed"}
    assert declared[("POST", "/api/embedding-model/test")] == {"embedding_model.tested"}


def test_the_agent_profile_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("GET", "/api/agent-profiles")] == set()
    assert declared[("GET", "/api/agent-profiles/agents")] == set()
    assert declared[("POST", "/api/agent-profiles")] == {"agent_profile.created"}
    assert declared[("PUT", "/api/agent-profiles/{profile_id}")] == {"agent_profile.changed"}
    assert declared[("DELETE", "/api/agent-profiles/{profile_id}")] == {"agent_profile.deleted"}
    assert declared[("POST", "/api/agent-profiles/{profile_id}/test")] == {"agent_profile.tested"}


def test_the_group_rule_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    rule = "/api/server-groups/{group_id}/agent-profiles"
    assert declared[("GET", rule)] == set()
    assert declared[("PUT", rule)] == {"server_group.agent_profiles_changed"}


def test_the_approval_policy_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    policy = "/api/server-groups/{group_id}/approval-policy"
    assert declared[("GET", policy)] == set()
    assert declared[("PUT", policy)] == {"server_group.approval_policy_changed"}


def test_the_proposal_approve_route_declares_its_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("POST", "/api/proposals/{proposal_id}/approve")] == {
        "approval.granted",
        "auth.mfa_used",
        "auth.mfa_failed",
    }


def test_the_proposal_edit_and_reject_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("POST", "/api/proposals/{proposal_id}/steps/{step}/command")] == {"approval.edited"}
    assert declared[("POST", "/api/proposals/{proposal_id}/reject")] == {"approval.rejected"}


def test_the_allowlist_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    allowlist = "/api/servers/{server_id}/allowlist"
    assert declared[("GET", allowlist)] == set()
    assert declared[("POST", allowlist)] == {"allowlist.added"}
    assert declared[("DELETE", f"{allowlist}/{{entry_id}}")] == {"allowlist.removed"}


def test_the_protected_process_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    names = "/api/server-groups/{group_id}/protected-processes"
    assert declared[("POST", names)] == {"protected_processes.name_added"}
    assert declared[("DELETE", f"{names}/{{name_id}}")] == {"protected_processes.name_removed"}


def test_the_workload_action_routes_declare_their_events():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("POST", "/api/servers/{server_id}/units/{unit}/actions")] == {"units.action_sent"}
    assert declared[("POST", "/api/servers/{server_id}/containers/{container_id}/actions")] == {
        "containers.action_sent"
    }


def test_the_agent_session_end_route_declares_its_event():
    declared = {
        (method, route.path): declared_actions(route)
        for route in api_routes(create_app())
        for method in route.methods
    }
    assert declared[("POST", "/api/agent-sessions/{session_id}/end")] == {"agent_session.ended"}


def _reads_the_event(file: str, test: str, action: str) -> bool:
    """Whether the test, or a function of its file that it calls, asks events() for the action, by its name or by its
    constant."""
    modules = (agent_actions, kb_actions, search_actions)
    constants = {name for module in modules for name, value in vars(module).items() if value == action}
    tree = ast.parse((TESTS / file).read_text(), filename=file)
    functions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if test not in functions:
        return False
    calls = [node for node in ast.walk(functions[test]) if isinstance(node, ast.Call)]
    called = {node.func.id for node in calls if isinstance(node.func, ast.Name)}
    calls += [
        node for name in called & set(functions) for node in ast.walk(functions[name]) if isinstance(node, ast.Call)
    ]
    for node in calls:
        if isinstance(node.func, ast.Name) and node.func.id == "events" and node.args:
            asked = node.args[0]
            if isinstance(asked, ast.Constant) and asked.value == action:
                return True
            if isinstance(asked, ast.Attribute) and asked.attr in constants:
                return True
            if isinstance(asked, ast.Name) and asked.id in constants:
                return True
    return False


@pytest.mark.parametrize("action", WITHOUT_A_ROUTE)
def test_an_event_without_a_route_is_read_by_the_test_named_for_it(action):
    file, test = WITHOUT_A_ROUTE[action]
    assert _reads_the_event(file, test, action), f"{file}::{test} does not read {action} back"
    assert not _reads_the_event(file, "test_that_is_gone", action)


def test_no_route_declares_an_event_named_as_without_one():
    declared = frozenset().union(*(declared_actions(route) for route in api_routes(create_app())))
    assert not declared & set(WITHOUT_A_ROUTE)


def sample_app() -> FastAPI:
    app = FastAPI()

    @app.post("/things")
    async def create_thing() -> None: ...

    @app.put("/things/{id}", dependencies=[audited("thing.updated")])
    async def update_thing(id: int) -> None: ...

    @app.get("/things")
    async def list_things() -> list[str]:
        return []

    return app


def test_the_check_reports_an_undeclared_route_of_a_sample_app():
    app = sample_app()
    assert unaudited_routes(app, {}) == ["POST /things"]
    assert unaudited_routes(app, {"POST /things": "reason"}) == []


def test_the_check_finds_the_actions_of_a_router_dependency():
    router = APIRouter(prefix="/things")

    @router.post("")
    async def create_thing() -> None: ...

    api = APIRouter(prefix="/api")
    api.include_router(router, dependencies=[audited("thing.created")])
    app = FastAPI()
    app.include_router(api)
    (route,) = api_routes(app)
    assert route.path == "/api/things"
    assert declared_actions(route) == {"thing.created"}
    assert unaudited_routes(app, {}) == []


def test_the_check_reports_websocket_routes_and_mounts():
    router = APIRouter(prefix="/api")

    @router.websocket("/ws")
    async def ws(websocket: WebSocket) -> None: ...

    app = FastAPI()
    app.include_router(router)
    app.mount("/static", FastAPI())
    assert unknown_routes(app) == ["APIWebSocketRoute /api/ws", "Mount /static"]
