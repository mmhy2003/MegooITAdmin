"""Every signed-in route says who may call it, except the few any signed-in person may use, pinned here."""

from fastapi import APIRouter, Depends, FastAPI
from routes import access_requirement, api_routes, undeclared_routes

from app.access.deps import (
    require_grant,
    require_group_admin,
    require_group_visible,
    require_owner,
    require_owner_or_auditor,
)
from app.access.permissions import Permission
from app.auth.deps import CurrentUser
from app.main import create_app

# Routes any signed-in person may call: each acts only on the person's own account.
ANY_SIGNED_IN: dict[str, str] = {
    "GET /api/auth/me": "a person reads their own account",
    "GET /api/auth/sessions": "a person lists their own sessions",
    "DELETE /api/auth/sessions/{session_id}": "a person ends one of their own sessions",
    "POST /api/auth/password": "a person changes their own password",
    "POST /api/auth/recovery-codes": "a person replaces their own recovery codes",
    "GET /api/server-groups": "the list filters itself by the person's access",
    "GET /api/servers": "the list filters itself by the person's access",
    "GET /api/server-tags": "the tags of the servers the person sees",
    "GET /api/ssh/public-key": "the platform's public key, which is not a secret",
    "GET /api/ssh/setup-script": "the setup script, which is in the public repository",
    "GET /api/metrics/overview": "the answer filters itself by the person's access",
    "GET /api/alerts": "the list filters itself by the person's access",
    "GET /api/alerts/events": "the events of the alerts of the servers the person sees",
    "POST /api/alerts/seen": "a person moves their own read mark",
    "GET /api/log-views": "the list and the save filter and check by the person itself",
    "POST /api/log-views": "the list and the save filter and check by the person itself",
    "PUT /api/log-views/{view_id}": "the list and the save filter and check by the person itself",
    "DELETE /api/log-views/{view_id}": "the list and the save filter and check by the person itself",
    "GET /api/secrets": "the list filters itself to the secrets the person manages",
    "GET /api/kb/entries": "the list filters itself to the entries the person may read",
    "GET /api/kb/review": "the queue holds only entries the person may verify",
    "GET /api/proposals": "the list and the read filter themselves by the person's access",
    "GET /api/proposals/{proposal_id}": "the list and the read filter themselves by the person's access",
    "POST /api/proposals/{proposal_id}/approve": "the service checks that the person manages the proposal's group",
    "POST /api/proposals/{proposal_id}/steps/{step}/command": (
        "the service checks that the person manages the proposal's group"
    ),
    "POST /api/proposals/{proposal_id}/reject": (
        "the service checks that the person manages the proposal's group or that their own agent session made it"
    ),
    "POST /api/proposals/{proposal_id}/viewed": "the service lets in only those who may read the proposal",
    "GET /api/agent-sessions": "a person lists their own agent sessions",
    "GET /api/agent-sessions/profiles": "the service checks that the person may start agent sessions",
    "POST /api/agent-sessions": "the service checks that the person may start agent sessions",
    "GET /api/agent-sessions/{session_id}": "the service lets only its own person, the Owner or an Auditor in",
    "POST /api/agent-sessions/{session_id}/messages": (
        "the service lets only its own person, the Owner or an Auditor in"
    ),
    "POST /api/agent-sessions/{session_id}/stop": "the service lets only its own person, the Owner or an Auditor in",
    "POST /api/agent-sessions/{session_id}/end": "the service lets only its own person in",
    "GET /api/search": "the grant filter leaves only what the person may open",
    "GET /api/audit/events": "the reading filters itself by the person's scope",
    "GET /api/audit/events/{seq}": "the reading filters itself by the person's scope",
    "GET /api/audit/events/{seq}/output": "the reading filters itself by the person's scope",
    "GET /api/audit/chain": "the reading filters itself by the person's scope",
    "GET /api/audit/approvals": "the reading filters itself by the person's scope",
    "GET /api/audit/approvals/{tool_call_id}": "the reading filters itself by the person's scope",
    "GET /api/audit/options": "the options are cut to the person's scope",
    "GET /api/audit/views": "the list and the save filter and check by the person itself",
    "POST /api/audit/views": "the list and the save filter and check by the person itself",
    "PUT /api/audit/views/{view_id}": "the list and the save filter and check by the person itself",
    "DELETE /api/audit/views/{view_id}": "the list and the save filter and check by the person itself",
}


def test_every_signed_in_route_declares_who_may_call_it():
    undeclared = undeclared_routes(create_app(), ANY_SIGNED_IN)
    assert undeclared == [], (
        f"{', '.join(undeclared)} say nothing about who may call them: add Depends(require_owner), "
        "require_grant(...), require_group_visible(...) or require_group_admin(...), or pin the route here with a reason"
    )


def test_any_signed_in_names_only_real_routes():
    real = {f"{method} {route.path}" for route in api_routes(create_app()) for method in route.methods}
    assert set(ANY_SIGNED_IN) <= real, f"pinned routes the app does not have: {sorted(set(ANY_SIGNED_IN) - real)}"


def sample_app() -> FastAPI:
    app = FastAPI()

    @app.get("/open")
    async def open_route() -> None: ...

    @app.get("/mine")
    async def mine(user: CurrentUser) -> None: ...

    @app.get("/admin", dependencies=[Depends(require_owner)])
    async def admin() -> None: ...

    @app.get("/watch", dependencies=[Depends(require_owner_or_auditor)])
    async def watch() -> None: ...

    @app.get("/g/{group_id}", dependencies=[Depends(require_grant(Permission.VIEW_LOGS))])
    async def logs() -> None: ...

    @app.get("/v/{group_id}", dependencies=[Depends(require_group_visible())])
    async def visible() -> None: ...

    @app.get("/a/{group_id}", dependencies=[Depends(require_group_admin())])
    async def manage() -> None: ...

    router = APIRouter(prefix="/users")

    @router.get("")
    async def users(user: CurrentUser) -> None: ...

    app.include_router(router, dependencies=[Depends(require_owner)])
    return app


def test_the_check_reports_an_undeclared_route_of_a_sample_app():
    app = sample_app()
    assert undeclared_routes(app, {}) == ["GET /mine"]
    assert undeclared_routes(app, {"GET /mine": "reason"}) == []


def test_access_requirement_names_what_the_route_needs():
    requirements = {context.path: access_requirement(context) for context in api_routes(sample_app())}
    assert requirements == {
        "/open": None,
        "/mine": None,
        "/admin": "owner",
        "/watch": "owner_or_auditor",
        "/g/{group_id}": "view_logs",
        "/v/{group_id}": "group",
        "/a/{group_id}": "admin",
        "/users": "owner",
    }


def test_the_check_routes_need_a_visible_group():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    for path in ("/api/servers/{server_id}/checks", "/api/servers/{server_id}/containers"):
        assert requirements.get(path) == "group", path


def test_the_log_allowlist_routes_need_a_visible_group_or_an_admin():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    collection = "/api/server-groups/{group_id}/log-allowlist"
    assert requirements.get(("GET", collection)) == "group"
    assert requirements.get(("POST", collection)) == "admin"
    assert requirements.get(("DELETE", f"{collection}/{{pattern_id}}")) == "admin"


def test_the_approval_policy_routes_need_a_visible_group_or_the_owner():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    policy = "/api/server-groups/{group_id}/approval-policy"
    assert requirements.get(("GET", policy)) == "group"
    assert requirements.get(("PUT", policy)) == "owner"


def test_the_group_rule_routes_need_the_owner():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    rule = "/api/server-groups/{group_id}/agent-profiles"
    assert requirements.get(("GET", rule)) == "owner"
    assert requirements.get(("PUT", rule)) == "owner"


def test_the_acp_agent_list_needs_the_owner():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    assert requirements.get(("GET", "/api/agent-profiles/agents")) == "owner"


def test_the_allowlist_routes_need_an_admin_of_the_servers_group():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    collection = "/api/servers/{server_id}/allowlist"
    assert requirements.get(("GET", collection)) == "admin"
    assert requirements.get(("POST", collection)) == "admin"
    assert requirements.get(("DELETE", f"{collection}/{{entry_id}}")) == "admin"


def test_the_protected_process_routes_need_a_visible_group_or_an_admin():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    collection = "/api/server-groups/{group_id}/protected-processes"
    assert requirements.get(("GET", collection)) == "group"
    assert requirements.get(("POST", collection)) == "admin"
    assert requirements.get(("DELETE", f"{collection}/{{name_id}}")) == "admin"


def test_the_log_listing_routes_need_view_logs():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    for path in ("/api/servers/{server_id}/log-units", "/api/servers/{server_id}/log-files"):
        assert requirements.get(path) == "view_logs", path


def test_the_unit_and_container_listings_need_view_processes():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    for path in ("/api/servers/{server_id}/units", "/api/servers/{server_id}/containers/live"):
        assert requirements.get(path) == "view_processes", path


def test_the_unit_log_lines_need_view_logs():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    path = "/api/servers/{server_id}/units/{unit}/log-lines"
    assert requirements.get(path) == "view_logs", path


def test_the_process_action_routes_need_manage_processes():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    for action in ("signal", "priority"):
        path = f"/api/servers/{{server_id}}/processes/{{pid}}/{action}"
        assert requirements.get(path) == "manage_processes", path


def test_the_workload_action_routes_need_manage_services():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    for path in ("/api/servers/{server_id}/units/{unit}/actions",
                 "/api/servers/{server_id}/containers/{container_id}/actions"):
        assert requirements.get(path) == "manage_services", path


def test_the_desktop_account_routes_need_an_admin():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
    }
    collection = "/api/servers/{server_id}/desktop-accounts"
    for method, path in (
        ("GET", collection),
        ("POST", collection),
        ("PATCH", f"{collection}/{{account_id}}"),
        ("DELETE", f"{collection}/{{account_id}}"),
    ):
        assert requirements.get((method, path)) == "admin", (method, path)


def test_the_secret_routes_need_manage_secrets():
    requirements = {
        (method, context.path): access_requirement(context)
        for context in api_routes(create_app())
        for method in context.original_route.methods
        if context.path.startswith("/api/secrets")
    }
    guarded = {key: value for key, value in requirements.items() if key != ("GET", "/api/secrets")}
    assert ("POST", "/api/secrets") in guarded
    for key, requirement in guarded.items():
        assert requirement == "manage_secrets", key


def test_the_desktop_access_route_needs_connect_desktop():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    assert requirements.get("/api/servers/{server_id}/desktop-access") == "connect_rdp"


def test_the_remote_session_routes_need_an_owner_or_an_auditor():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    for path in ("/api/remote-sessions", "/api/remote-sessions/{session_id}"):
        assert requirements.get(path) == "owner_or_auditor", path


def test_the_file_routes_need_connect_ssh_and_file_actions_an_owner_or_an_auditor():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    files = [path for path in requirements if path.startswith("/api/remote-sessions/{session_id}/files")]
    assert files
    for path in files:
        assert requirements[path] == "connect_ssh", path
    assert requirements.get("/api/remote-sessions/{session_id}/file-actions") == "owner_or_auditor"


def test_the_drive_routes_need_connect_desktop():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    drive = [path for path in requirements if path.startswith("/api/remote-sessions/{session_id}/drive")]
    session = "/api/remote-sessions/{session_id}"
    assert sorted(drive) == [f"{session}/drive", f"{session}/drive/content"]
    for path in drive:
        assert requirements[path] == "connect_rdp", path


def test_the_second_factor_route_needs_connect_ssh_or_connect_desktop():
    requirements = {context.path: access_requirement(context) for context in api_routes(create_app())}
    assert requirements.get("/api/server-groups/{group_id}/second-factor") == "connect_ssh|connect_rdp"
