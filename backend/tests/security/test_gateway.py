"""The gateway's security suite (PRD §8.1, §8.4), run by make test-security. A canary secret allowed on a server the
person sees is in no tool answer, tool call row, audit event or log record after every read tool ran; no session
token is in an event or a log record; the gateway's role cannot read a value, a transcript or a person's credentials,
cannot insert an execution and cannot run a forbidden tool call; a hidden server answers exactly as a missing one; and
a person disabled between two calls is refused the second."""

import logging

import pytest
from approvals_helpers import CHECK_VIOLATION, INSUFFICIENT_PRIVILEGE, as_role
from auth_helpers import audit_rows
from canary import fresh
from conftest import owner_session
from executor_helpers import stored_secret
from gateway_helpers import call, gateway_settings, make_inventory, mcp_client, running
from httpx import AsyncClient
from security.test_secret_leak import assert_no_form
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.agents.models import ToolCall
from app.core.db_roles import GATEWAY_ROLE
from app.gateway import tokens
from app.gateway.main import create_app

OTHER_KEY = "another-gateway-key-0123456789-abcdefghij"
CALLS = [
    ("list_servers", {}),
    ("get_server", {"server": "web-1"}),
    ("query_metrics", {"server": "web-1", "metrics": ["cpu.used_percent"], "last": "1h"}),
    ("list_secrets", {}),
]
TOOLS_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_servers", "arguments": {}}}


@pytest.fixture
async def world(clean_auth, gateway_sessions, caplog: pytest.LogCaptureFixture):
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


async def test_no_form_of_a_canary_secret_leaves_the_gateway(executor, vault_door, world, caplog):
    url, inventory = world
    canary = fresh("agent-secret").value
    await stored_secret("CANARY", canary, server_id=inventory.staging.id)

    answers = []
    for token in (inventory.owner_token, inventory.operator_token):
        async with mcp_client(url, token) as session:
            for name, arguments in CALLS:
                result = await session.call_tool(name, arguments)
                assert not result.is_error, (name, result.content)
                answers += [content.text for content in result.content]

    assert any("CANARY" in answer for answer in answers)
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
        "SELECT * FROM agent_messages",
        "SELECT * FROM secret_usage",
        "SELECT password_hash FROM users",
        "SELECT totp_secret FROM users",
        "SELECT email FROM users",
        "INSERT INTO executions (id, approval_id, server_id, server_name, command)"
        " VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'probe', 'true')",
        "UPDATE servers SET name = name",
        "SELECT api_key FROM decision_model",
    ],
    ids=[
        "secret_values",
        "agent_messages",
        "secret_usage",
        "password_hash",
        "totp_secret",
        "email",
        "insert-execution",
        "update-servers",
        "model-key",
    ],
)
async def test_the_gateway_role_is_refused(database_at_head, sql):
    await denied(sql)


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

