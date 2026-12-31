"""The gateway's door (PRD §8.1): POST /mcp admits only a token signed with the gateway's key, for an open agent
session whose person is not disabled; a write-up's token works while its write-up runs, on an ended session too. Each
refusal answers 401, writes gateway.access_denied and no tool call. The health route needs no token, and a body past
256 KiB is refused before anything is read."""

import uuid

import pytest
from agents_helpers import make_write_up
from approvals_helpers import as_role
from auth_helpers import audit_rows, events
from gateway_helpers import (
    TEST_KEY,
    gateway_settings,
    make_agent_session,
    make_person,
    mcp_client,
    running,
)
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.gateway import __main__ as process
from app.gateway import tokens
from app.gateway.main import MAX_BODY, create_app

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "probe", "version": "1"}},
}
OTHER_KEY = "another-gateway-key-0123456789-abcdefghij"


@pytest.fixture
def gateway(clean_auth, gateway_sessions):
    return create_app(gateway_settings(), sessions=gateway_sessions)


def client(app) -> AsyncClient:
    """A client of the gateway that calls from 127.0.0.1, without its lifespan: the door answers before MCP does."""
    return AsyncClient(transport=ASGITransport(app, client=("127.0.0.1", 50000)), base_url="http://test")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def tool_call_count() -> int:
    return await as_role("SELECT count(*) FROM tool_calls")


async def assert_denied_once(reason: str) -> None:
    [event] = await events("gateway.access_denied")
    assert (event.actor_type, event.actor_name, event.result) == ("system", "gateway", "failure")
    assert event.result_detail == {"reason": reason}
    assert event.source_ip is not None
    assert await tool_call_count() == 0


async def post_mcp(app, headers: dict[str, str]):
    async with client(app) as http:
        return await http.post("/mcp", json=INITIALIZE, headers=headers)


@pytest.mark.parametrize(
    "token",
    [None, "x", "other_key", "missing_session"],
    ids=["no-header", "bearer-x", "another-key", "missing-session"],
)
async def test_a_bad_token_gives_401_invalid_token_and_one_event(gateway, token):
    if token == "other_key":
        token = tokens.make(OTHER_KEY, await make_agent_session(await make_person("ana@example.com")))
    elif token == "missing_session":
        token = tokens.make(TEST_KEY, uuid.uuid4())
    headers = {} if token is None else bearer(token)

    response = await post_mcp(gateway, headers)

    assert (response.status_code, response.json()) == (401, {"error": "invalid_token"})
    await assert_denied_once("invalid_token")
    if token not in (None, "x"):  # a signed token's text, too long to occur in a row by chance
        assert all(token not in row for row in await audit_rows())


async def test_an_ended_session_gives_401_session_ended(gateway):
    token = tokens.make(TEST_KEY, await make_agent_session(await make_person("ana@example.com"), ended=True))

    response = await post_mcp(gateway, bearer(token))

    assert (response.status_code, response.json()) == (401, {"error": "session_ended"})
    await assert_denied_once("session_ended")
    assert all(token not in row for row in await audit_rows())


async def test_a_disabled_person_gives_401_person_disabled(gateway):
    token = tokens.make(TEST_KEY, await make_agent_session(await make_person("ana@example.com", disabled=True)))

    response = await post_mcp(gateway, bearer(token))

    assert (response.status_code, response.json()) == (401, {"error": "person_disabled"})
    await assert_denied_once("person_disabled")
    assert all(token not in row for row in await audit_rows())


async def test_a_platform_token_is_refused_on_an_ended_session(gateway):
    session_id = await make_agent_session(await make_person("ana@example.com"), ended=True)
    await make_write_up(session_id)
    token = tokens.make(TEST_KEY, session_id, "platform")

    response = await post_mcp(gateway, bearer(token))

    assert (response.status_code, response.json()) == (401, {"error": "session_ended"})
    await assert_denied_once("session_ended")


async def test_a_write_up_token_works_on_an_ended_session_only_while_its_write_up_runs(gateway):
    ana = await make_person("ana@example.com")
    session_id = await make_agent_session(ana, ended=True)
    await make_write_up(session_id, "failed")
    await make_write_up(await make_agent_session(ana))  # another session's
    token = tokens.make(TEST_KEY, session_id, "write_up")

    before = await post_mcp(gateway, bearer(token))
    await assert_denied_once("no_write_up")
    write_up_id = await make_write_up(session_id)
    async with running(gateway) as url, mcp_client(url, token) as session:
        assert (await session.list_tools()).tools
    agents = await post_mcp(gateway, bearer(tokens.make(TEST_KEY, session_id)))
    await as_role(
        "UPDATE agent_write_ups SET state = 'done', finished_at = now() WHERE id = :id RETURNING id",
        {"id": write_up_id},
    )
    after = await post_mcp(gateway, bearer(token))

    for refused, reason in ((before, "no_write_up"), (agents, "session_ended"), (after, "no_write_up")):
        assert (refused.status_code, refused.json()) == (401, {"error": reason})
    assert all(token not in row for row in await audit_rows())


async def test_a_write_up_token_is_refused_on_an_open_session_without_a_write_up(gateway):
    token = tokens.make(TEST_KEY, await make_agent_session(await make_person("ana@example.com")), "write_up")

    response = await post_mcp(gateway, bearer(token))

    assert (response.status_code, response.json()) == (401, {"error": "no_write_up"})
    await assert_denied_once("no_write_up")


async def test_a_disabled_persons_write_up_token_is_refused(gateway):
    session_id = await make_agent_session(await make_person("ana@example.com", disabled=True))
    await make_write_up(session_id)

    response = await post_mcp(gateway, bearer(tokens.make(TEST_KEY, session_id, "write_up")))

    assert (response.status_code, response.json()) == (401, {"error": "person_disabled"})
    await assert_denied_once("person_disabled")


async def test_health_needs_no_token(gateway):
    async with client(gateway) as http:
        response = await http.get("/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_a_body_past_the_limit_gives_413_and_no_event(gateway):
    token = tokens.make(TEST_KEY, await make_agent_session(await make_person("ana@example.com")))
    body = b"x" * (300 * 1024)
    assert len(body) > MAX_BODY

    async with client(gateway) as http:
        sized = await http.post("/mcp", content=body, headers=bearer(token))

        async def chunks():
            for start in range(0, len(body), 64 * 1024):
                yield body[start : start + 64 * 1024]

        streamed = await http.post("/mcp", content=chunks(), headers=bearer(token))

    for response in (sized, streamed):
        assert (response.status_code, response.json()) == (413, {"error": "too_large"})
    assert await events("gateway.access_denied") == []


async def test_a_good_token_initializes_and_lists_the_tools(gateway):
    token = tokens.make(TEST_KEY, await make_agent_session(await make_person("ana@example.com")))

    async with running(gateway) as url, mcp_client(url, token) as session:
        listed = await session.list_tools()

    assert sorted(tool.name for tool in listed.tools) == [
        "get_server",
        "kb_read",
        "kb_search",
        "kb_write",
        "list_processes",
        "list_secrets",
        "list_servers",
        "query_metrics",
        "read_file",
        "read_logs",
        "run_command",
        "write_file",
    ]
    assert await events("gateway.access_denied") == []


def test_a_short_key_stops_the_start():
    settings = gateway_settings().model_copy(update={"gateway_session_key": "k" * 31})

    with pytest.raises(RuntimeError, match="GATEWAY_SESSION_KEY"):
        create_app(settings)


@pytest.mark.parametrize("key", ["k" * 31, None], ids=["short", "missing"])
def test_the_gateway_does_not_start_with_a_short_key(monkeypatch: pytest.MonkeyPatch, capsys, key):
    settings = get_settings().model_copy(update={"gateway_session_key": key})
    monkeypatch.setattr(process, "get_settings", lambda: settings)

    with pytest.raises(SystemExit) as stopped:
        process.main()

    assert stopped.value.code == 1
    err = capsys.readouterr().err
    assert "GATEWAY_SESSION_KEY" in err
    if key:
        assert key not in err
