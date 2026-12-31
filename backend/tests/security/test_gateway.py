"""The gateway's security suite (PRD §8.1, §8.4), run by make test-security. A canary secret allowed on a server the
person sees is in no tool answer, tool call row, audit event or log record after every read tool ran; no session
token is in an event or a log record; the gateway's role cannot read a value, a transcript or a person's credentials,
cannot insert an execution and cannot run a forbidden tool call; a hidden server answers exactly as a missing one; and
a server hidden by the group rule of agent profiles answers exactly as a missing one for every tool that names a
server, and its event holds no canary; an entry of the knowledge base the person may not see answers exactly as a
missing one, and no search names it; and a person disabled between two calls is refused the second. Each server tool,
run once with a canary named as a secret, in a file and in a log line, leaves none in a tool call row, an approvals
row, an event or a log record, and the execution keeps its output redacted for the named secret; the gateway's role
cannot decide an approval. A session token opens only its purpose's tools: any other answers as one that does not exist
and leaves no tool call, approval or execution. A token whose purpose was changed, and an agent's own token on an ended
session whose write-up runs, open nothing."""

import asyncio
import json
import logging
import time
import uuid

import pytest
from agents_helpers import make_write_up
from approvals_helpers import CHECK_VIOLATION, INSUFFICIENT_PRIVILEGE, approve, as_role
from auth_helpers import audit_rows, make_user
from canary import fresh
from conftest import owner_session
from executor_helpers import stored_secret
from gateway.test_gateway_group_rule import CALLS as SERVER_CALLS
from gateway.test_gateway_group_rule import set_rule
from gateway_helpers import (
    TEST_KEY,
    call,
    fake_server_in,
    gateway_settings,
    gateway_with_executor,
    make_inventory,
    mcp_client,
    running,
)
from httpx import AsyncClient
from kb_helpers import draft, person_author, save_as
from logs_helpers import log_file
from security.test_secret_leak import assert_no_form
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.agents.models import ToolCall
from app.approvals.models import Approval
from app.core.db_roles import GATEWAY_ROLE
from app.gateway import tokens
from app.gateway.main import create_app
from app.gateway.tools import PLATFORM_TOOLS, TOOLS, WRITE_UP_TOOLS
from app.kb import service as kb_service
from app.logs.models import LogFileAllowlist

OTHER_KEY = "another-gateway-key-0123456789-abcdefghij"
CALLS = [
    ("list_servers", {}),
    ("get_server", {"server": "web-1"}),
    ("query_metrics", {"server": "web-1", "metrics": ["cpu.used_percent"], "last": "1h"}),
    ("list_secrets", {}),
    ("kb_search", {"query": "canary"}),
]
TOOLS_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_servers", "arguments": {}}}


@pytest.fixture
async def world(clean_auth, clean_embedding_model, gateway_sessions, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG, logger="app.gateway")
    inventory = await make_inventory()
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)) as url:
        yield url, inventory


def log_texts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [text for record in caplog.records for text in (record.getMessage(), repr(record.args))]


async def tool_call_texts() -> list[str]:
    async with owner_session() as session:
        rows = await session.execute(text("SELECT arguments::text, detail FROM tool_calls"))
        return [f"{arguments} {detail}" for arguments, detail in rows]


async def entry_in(group_id: uuid.UUID, title: str, body: str) -> uuid.UUID:
    """The ID of a new runbook of the group, saved by a new Owner as the backend saves it."""
    author, _ = await make_user(email=f"{uuid.uuid4().hex[:8]}@example.com", name="Author", platform_role="owner")
    fields = draft(title=title, body=body)
    return (await save_as(await person_author(author), kb_service.create, group_id, "runbook", fields)).entry.id


async def test_no_form_of_a_canary_secret_leaves_the_gateway(executor, vault_door, world, caplog):
    url, inventory = world
    canary = fresh("agent-secret").value
    await stored_secret("CANARY", canary, server_id=inventory.staging.id)
    await entry_in(inventory.staging.server_group_id, "Rotate the key", f"The key was {canary.decode()}.")

    answers = []
    for token in (inventory.owner_token, inventory.operator_token):
        async with mcp_client(url, token) as session:
            for name, arguments in CALLS:
                result = await session.call_tool(name, arguments)
                assert not result.is_error, (name, result.content)
                answers += [content.text for content in result.content]

    assert any("CANARY" in answer for answer in answers)
    assert sum("The key was [REDACTED:CANARY]." in answer for answer in answers) == 2  # each person's search
    places = {
        "a tool answer": answers,
        "a tool_calls row": await tool_call_texts(),
        "an audit event": await audit_rows(),
        "a log record": log_texts(caplog),
    }
    for where, found in places.items():
        for item in found:
            assert_no_form(canary, item, f"the canary in {where}")


async def test_no_session_token_is_in_an_event_or_a_log_record(world, caplog):
    url, inventory = world
    forged = tokens.make(OTHER_KEY, inventory.admin_session)
    tampered = inventory.operator_token[:-1] + ("0" if inventory.operator_token[-1] != "0" else "1")

    async with AsyncClient() as http:
        for token in (forged, tampered):
            response = await http.post(url + "/mcp", json=TOOLS_CALL, headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 401
    for token in (inventory.owner_token, inventory.operator_token):
        async with mcp_client(url, token) as session:
            assert (await call(session, "list_servers", {}))[0] is False

    found = await audit_rows() + log_texts(caplog)
    assert any("access denied" in item for item in found)
    for token in (forged, tampered, inventory.owner_token, inventory.operator_token):
        mac = token.split(".")[1]
        assert not [item for item in found if mac in item], "a session token in an event or a log record"


async def denied(sql: str, params: dict | None = None) -> None:
    """Asserts that the gateway's role lacks the privilege for the statement. Nothing is committed."""
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {GATEWAY_ROLE}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql), params or {})
        assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE
        await session.rollback()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM secret_values",
        "SELECT content FROM agent_messages",
        "SELECT * FROM secret_usage",
        "SELECT password_hash FROM users",
        "SELECT totp_secret FROM users",
        "SELECT email FROM users",
        "INSERT INTO executions (id, approval_id, server_id, server_name, command)"
        " VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'probe', 'true')",
        "UPDATE servers SET name = name",
        "SELECT api_key FROM decision_model",
        "SELECT api_key FROM agent_profiles",
        "SELECT token_budget FROM agent_profiles",
        "SELECT api_key FROM embedding_model",
        "UPDATE embedding_model SET model = 'x'",
        "DELETE FROM kb_entries",
        "UPDATE kb_versions SET verified_at = now()",
    ],
    ids=[
        "secret_values",
        "agent_messages-content",
        "secret_usage",
        "password_hash",
        "totp_secret",
        "email",
        "insert-execution",
        "update-servers",
        "model-key",
        "profile-key",
        "token-budget",
        "embedding-key",
        "embedding-model",
        "delete-entry",
        "verify-version",
    ],
)
async def test_the_gateway_role_is_refused(database_at_head, sql):
    await denied(sql)


@pytest.mark.parametrize(
    "column",
    [
        "state",
        "approver_id",
        "approved_at",
        "second_approver_id",
        "second_approved_at",
        "second_factor_at",
        "rejected_by_id",
        "reason",
        "decided_at",
    ],
)
async def test_the_gateway_role_cannot_update_an_approvals_decision(database_at_head, column):
    await denied(f"UPDATE approvals SET {column} = NULL")


async def test_the_gateway_role_cannot_record_a_forbidden_call_as_run(world):
    _, inventory = world

    with pytest.raises(DBAPIError) as exc:
        await as_role(
            "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
            " VALUES (gen_random_uuid(), :session, 'run_command', '{}', 'forbidden', 'run')",
            {"session": inventory.admin_session},
            GATEWAY_ROLE,
        )
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert "tool_calls_forbidden_check" in str(exc.value.orig)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_server", {}),
        ("query_metrics", {"metrics": ["cpu.used_percent"], "last": "1h"}),
        ("list_secrets", {}),
    ],
)
async def test_a_hidden_server_answers_as_a_missing_one(world, name, arguments):
    url, inventory = world

    async with mcp_client(url, inventory.operator_token) as session:
        hidden = await call(session, name, {"server": "db-1", **arguments})
        missing = await call(session, name, {"server": "no-such-server", **arguments})

    assert hidden == missing == (True, {"error": "server_not_found"})
    async with owner_session() as session:
        rows = (await session.scalars(select(ToolCall).where(ToolCall.tool == name))).all()
    assert sorted((row.arguments["server"], row.state) for row in rows) == [
        ("db-1", "blocked"),
        ("no-such-server", "failed"),
    ]


@pytest.mark.parametrize(("name", "arguments"), SERVER_CALLS, ids=[name for name, _ in SERVER_CALLS])
async def test_a_server_hidden_by_the_group_rule_answers_as_a_missing_one(vault_door, world, name, arguments):
    url, inventory = world
    canary = fresh("agent-secret").value
    await stored_secret("CANARY", canary, server_id=inventory.staging.id)
    # The Operator's session has no profile, so a group on the rule "listed" is closed to it.
    await set_rule(inventory.staging.server_group_id, "listed")
    extra = {"secrets": ["CANARY"]} if name == "run_command" else {}

    def naming(server: str) -> dict:
        return {"servers": [server]} if name == "run_command" else {"server": server}

    async with mcp_client(url, inventory.operator_token) as session:
        hidden = await call(session, name, {**naming("web-1"), **arguments, **extra})
        missing = await call(session, name, {**naming("no-such-server"), **arguments, **extra})

    assert hidden == missing == (True, {"error": "server_not_found"})
    async with owner_session() as session:
        rows = (await session.scalars(select(ToolCall).where(ToolCall.tool == name))).all()
    named = [row.arguments["servers"][0] if name == "run_command" else row.arguments["server"] for row in rows]
    assert sorted(zip(named, [(row.state, row.detail) for row in rows], strict=True)) == [
        ("no-such-server", ("failed", "server_not_found")),
        ("web-1", ("blocked", "profile_not_allowed")),
    ]
    events = await audit_rows()
    assert any("profile_not_allowed" in event for event in events)
    for event in events:
        assert_no_form(canary, event, "the canary in an event of a server hidden by the group rule")


async def test_a_hidden_entry_answers_as_a_missing_one(vault_door, world):
    url, inventory = world
    title = "Payroll database restore"
    hidden = await entry_in(inventory.production.server_group_id, title, "Restore the payroll dump.")
    calls = [("kb_read", {}), ("kb_write", {"base_version": 1, "body": "Mine now."})]

    async with mcp_client(url, inventory.operator_token) as session:
        for name, arguments in calls:
            unseen = await session.call_tool(name, {"entry_id": str(hidden), **arguments})
            missing = await session.call_tool(name, {"entry_id": str(uuid.uuid4()), **arguments})
            for answer in (unseen, missing):
                answer.meta.pop("megooitadmin/tool_call_id")  # each call's own random ID
            assert unseen.model_dump_json() == missing.model_dump_json(), name
            assert unseen.is_error and json.loads(unseen.content[0].text) == {"error": "entry_not_found"}, name
        found = await call(session, "kb_search", {"query": title})
    async with mcp_client(url, inventory.owner_token) as session:
        _, seen = await call(session, "kb_search", {"query": title})

    assert found == (False, {"results": [], "meaning_search": "off"})
    assert [result["id"] for result in seen["results"]] == [str(hidden)]
    async with owner_session() as session:
        rows = (await session.scalars(select(ToolCall).where(ToolCall.tool.in_(["kb_read", "kb_write"])))).all()
        versions = await session.scalar(text("SELECT count(*) FROM kb_versions"))
    assert sorted((row.tool, row.state, row.arguments["entry_id"] == str(hidden)) for row in rows) == [
        ("kb_read", "blocked", True),
        ("kb_read", "failed", False),
        ("kb_write", "blocked", True),
        ("kb_write", "failed", False),
    ]
    assert versions == 1


async def test_a_person_disabled_between_two_calls_is_refused_the_second(world):
    url, inventory = world

    async with mcp_client(url, inventory.operator_token) as session:
        assert (await call(session, "list_servers", {}))[0] is False
    await as_role("UPDATE users SET disabled_at = now() WHERE id = :id", {"id": inventory.operator})
    async with AsyncClient() as http:
        response = await http.post(
            url + "/mcp", json=TOOLS_CALL, headers={"Authorization": f"Bearer {inventory.operator_token}"}
        )

    assert (response.status_code, response.json()) == (401, {"error": "person_disabled"})


# Arguments that every tool's schema takes, so that a refusal can only come from the token's purpose.
ENTRY_ID = str(uuid.uuid4())
ARGUMENTS = {
    **{
        name: {**({"servers": ["web-1"]} if name == "run_command" else {"server": "web-1"}), **arguments}
        for name, arguments in SERVER_CALLS
    },
    "list_servers": {},
    "kb_search": {"query": "disk full"},
    "kb_read": {"entry_id": ENTRY_ID},
    "kb_write": {"type": "resolution", "title": "Disk full", "body": "Remove the old logs.", "servers": ["web-1"]},
    "resolution_worked": {"entry_id": ENTRY_ID, "evidence": "The disk is at 40 percent."},
    "recall": {"message": "web-1 is full"},
}
OPENED = {"agent": set(TOOLS), "platform": {"recall"}, "write_up": set(WRITE_UP_TOOLS)}
EVERY_TOOL = set(TOOLS) | set(PLATFORM_TOOLS) | set(WRITE_UP_TOOLS)


def test_the_purposes_cases_name_every_tool():
    specs = TOOLS | PLATFORM_TOOLS | WRITE_UP_TOOLS
    assert set(ARGUMENTS) == set(specs)
    for name, spec in specs.items():
        spec.arguments.model_validate(ARGUMENTS[name])
    assert set(OPENED) == set(tokens.PURPOSES)


@pytest.mark.parametrize("purpose", tokens.PURPOSES)
async def test_a_token_opens_no_tool_of_another_purpose(world, purpose):
    url, inventory = world
    await make_write_up(inventory.admin_session)
    closed = sorted(EVERY_TOOL - OPENED[purpose])
    assert closed

    async with mcp_client(url, tokens.make(TEST_KEY, inventory.admin_session, purpose)) as session:
        answers = {name: await call(session, name, ARGUMENTS[name]) for name in closed}

    assert answers == {name: (True, {"error": "unknown_tool"}) for name in closed}
    for table in ("tool_calls", "approvals", "executions", "kb_entries", "kb_worked"):
        assert await as_role(f"SELECT count(*) FROM {table}") == 0, table


async def test_the_platforms_token_opens_recall(world):
    url, inventory = world

    async with mcp_client(url, tokens.make(TEST_KEY, inventory.admin_session, "platform")) as session:
        answer = await call(session, "recall", ARGUMENTS["recall"])

    assert answer == (False, {"entries": []})


def with_purpose(token: str, purpose: str) -> str:
    """The token with another purpose written in it, and the MAC it had."""
    parts = token.split(".")
    named = [] if purpose == "agent" else [purpose]
    return ".".join([parts[0], *named, parts[-1]])


async def refused_token(url: str, token: str) -> tuple[int, dict]:
    async with AsyncClient() as http:
        response = await http.post(url + "/mcp", json=TOOLS_CALL, headers={"Authorization": f"Bearer {token}"})
    return response.status_code, response.json()


async def test_a_token_whose_purpose_was_changed_is_refused(world):
    url, inventory = world
    session_id = inventory.admin_session
    await make_write_up(session_id)
    changes = [(own, other) for own in tokens.PURPOSES for other in tokens.PURPOSES if own != other]

    for own, other in changes:
        token = tokens.make(TEST_KEY, session_id, own)
        assert with_purpose(token, own) == token
        answer = await refused_token(url, with_purpose(token, other))
        assert answer == (401, {"error": "invalid_token"}), (own, other)

    assert await as_role("SELECT count(*) FROM tool_calls") == 0


async def test_an_agents_token_on_an_ended_session_is_refused_while_its_write_up_runs(world):
    """An ACP agent holds its session's token after the end: the write-up reopens nothing for it."""
    url, inventory = world
    await as_role("UPDATE agent_sessions SET ended_at = now() WHERE id = :id", {"id": inventory.admin_session})
    await make_write_up(inventory.admin_session)

    assert await refused_token(url, inventory.admin_token) == (401, {"error": "session_ended"})
    platform = tokens.make(TEST_KEY, inventory.admin_session, "platform")
    assert await refused_token(url, platform) == (401, {"error": "session_ended"})

    async with mcp_client(url, tokens.make(TEST_KEY, inventory.admin_session, "write_up")) as session:
        assert (await call(session, "kb_search", ARGUMENTS["kb_search"]))[0] is False


@pytest.fixture
async def proposing(clean_auth, gateway_sessions, executor_sessions, executor, fake_server, caplog):
    """The gateway reaching the executor's door, and app-1 of staging on the fake server, at DEBUG for every logger of
    the app."""
    caplog.set_level(logging.DEBUG, logger="app")
    inventory = await make_inventory()
    server = await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    async with gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield url, inventory, server


async def approved_call(url: str, inventory, tool: str, arguments: dict) -> tuple[bool, dict]:
    """Calls the tool as the Admin's agent and approves its one waiting approval as the Owner."""

    async def calling() -> tuple[bool, dict]:
        async with mcp_client(url, inventory.admin_token) as session:
            return await call(session, tool, {"reason": "Look into it", **arguments})

    task = asyncio.create_task(calling())
    deadline = time.monotonic() + 20
    while True:
        async with owner_session() as session:
            waiting = (await session.scalars(select(Approval).where(Approval.state == "pending"))).all()
        if waiting or time.monotonic() > deadline:
            [row] = waiting
            break
        await asyncio.sleep(0.1)
    await approve(row.id, inventory.owner)
    return await asyncio.wait_for(task, 60)


async def approval_texts() -> list[str]:
    async with owner_session() as session:
        return list(await session.scalars(text("SELECT a::text FROM approvals a")))


async def test_no_canary_of_a_server_tool_is_in_a_tool_call_an_approval_an_event_or_a_log(
    proposing, fake_server, caplog
):
    url, inventory, server = proposing
    secret, in_file, in_log = fresh("named-secret").value, fresh("file").value, fresh("log-line").value
    await stored_secret("CANARY", secret, server_id=server.id, group_id=server.server_group_id)
    home = fake_server.exec("getent", "passwd", "megoo").stdout.split(":")[5]
    path = f"{home}/canary-{uuid.uuid4().hex[:8]}.conf"
    content = f"port 80\n{in_file.decode()}\n"
    written = fake_server.exec("sh", "-c", 'cat > "$1"', "sh", path, input=content, user="megoo")
    assert written.returncode == 0, written.stderr
    log = log_file("canary")
    fake_server.append(log, f"{in_log.decode()}\n")
    async with owner_session() as session:
        session.add(LogFileAllowlist(server_group_id=server.server_group_id, pattern="/var/log/nginx/*.log"))
        await session.commit()

    calls = [
        ("run_command", {"servers": ["app-1"], "command": 'echo "$CANARY"', "secrets": ["CANARY"]}),
        ("read_file", {"server": "app-1", "path": path}),
        ("write_file", {"server": "app-1", "path": path, "edits": [{"old": "port 80", "new": "port 8080"}]}),
        ("read_logs", {"server": "app-1", "source": {"kind": "file", "path": log}}),
        ("list_processes", {"server": "app-1"}),
    ]
    for tool, arguments in calls:
        if tool in ("run_command", "write_file"):
            arguments = {**arguments, "expected_effect": "Something changes", "undo": "Change it back"}
        is_error, answer = await approved_call(url, inventory, tool, arguments)
        assert not is_error and answer["outcome"] == "run", (tool, answer)

    async with owner_session() as session:
        outputs = dict((await session.execute(text("SELECT command, output FROM executions"))).all())
    # Outputs are kept redacted for the named secrets only: the file and the log line are there, the secret is not.
    assert outputs['echo "$CANARY"'] == "[REDACTED:CANARY]\n"
    assert any(in_file.decode() in output for output in outputs.values())
    assert any(in_log.decode() in output for output in outputs.values())
    for output in outputs.values():
        assert_no_form(secret, output, "the named secret in an execution's output")
    places = {
        "a tool_calls row": await tool_call_texts(),
        "an approvals row": await approval_texts(),
        "an audit event": await audit_rows(),
        "a log record": log_texts(caplog),
    }
    for where, found in places.items():
        for item in found:
            for canary in (secret, in_file, in_log):
                assert_no_form(canary, item, f"a canary in {where}")
