"""The model relay (MITA-54): a sandbox's request reaches its profile's provider with the same method, path, query and
body, and the real key in the header the relay token came in. The answer comes back as the provider sends it,
redirects included. Each refusal answers its status and {error}; a refused token is audited without what was sent,
and nothing of a request is logged but its session, method, status and sizes."""

import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

import httpx
import pytest
from agents_helpers import make_profile, make_session, make_write_up
from approvals_helpers import as_role
from auth_helpers import audit_rows, events
from gateway_helpers import make_agent_session, make_person, running
from relay_helpers import CHUNKS, KEY, Upstream, relay_app
from vault_door_helpers import refusing_door

from app.relay import tokens
from app.relay.keys import KeyCache

CANARY = "sk-canary-relay-5d1f0c7a2b"
OTHER_KEY = "another-relay-key-0123456789-abcdefghijk"
BODY = b'{"model": "megoo", "messages": [{"role": "user", "content": "body-canary"}]}'


@dataclass
class Setup:
    upstream: Upstream
    session_id: UUID
    token: str


@pytest.fixture
async def upstream():
    provider = Upstream()
    async with provider.serving() as url:
        provider.url = url
        yield provider


@pytest.fixture
async def setup(vault_door, upstream) -> Setup:
    person = await make_person("relay@example.com")
    profile_id = await make_profile(api_base=upstream.url + "/v1", key=CANARY, token_budget=None)
    session_id = await make_session(person, profile_id)
    return Setup(upstream, session_id, tokens.make(KEY, session_id))


@asynccontextmanager
async def relay(relay_sessions, executor_sessions, **kw):
    """The relay served on a free port, and a client of it."""
    async with (
        running(relay_app(relay_sessions, executor_sessions, **kw)) as url,
        httpx.AsyncClient(base_url=url, timeout=30) as client,
    ):
        yield client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_a_bearer_request_reaches_the_provider_with_the_real_key(setup, relay_sessions, executor_sessions):
    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post(
            "/chat/completions?stream=false&x=1", content=BODY, headers=bearer(setup.token)
        )

    assert (response.status_code, response.json()) == (200, {"answer": "from the provider"})
    [received] = setup.upstream.received
    assert (received["method"], received["path"], received["query"], received["body"]) == (
        "POST",
        "/v1/chat/completions",
        "stream=false&x=1",
        BODY,
    )
    assert received["headers"]["authorization"] == f"Bearer {CANARY}"
    assert setup.token not in str(received)
    assert CANARY not in response.text


async def test_a_get_keeps_its_method(setup, relay_sessions, executor_sessions):
    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.get("/models", headers=bearer(setup.token))

    assert response.status_code == 200
    [received] = setup.upstream.received
    assert (received["method"], received["path"], received["body"]) == ("GET", "/v1/models", b"")


async def test_an_api_key_header_gets_the_key_back_in_the_same_header(setup, relay_sessions, executor_sessions):
    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/messages", content=BODY, headers={"x-api-key": setup.token})

    assert response.status_code == 200
    [received] = setup.upstream.received
    assert received["headers"]["x-api-key"] == CANARY
    assert "authorization" not in received["headers"]
    assert setup.token not in str(received)


async def test_other_credential_headers_and_cookies_are_removed(setup, relay_sessions, executor_sessions):
    headers = {
        **bearer(setup.token),
        "api-key": "sandbox-api-key",
        "x-goog-api-key": "sandbox-goog-key",
        "proxy-authorization": "Basic c2FuZGJveA==",
        "cookie": "session=sandbox-cookie",
        "anthropic-version": "2023-06-01",
    }
    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/messages", content=BODY, headers=headers)

    assert response.status_code == 200
    [received] = setup.upstream.received
    for name in ("api-key", "x-goog-api-key", "x-api-key", "proxy-authorization", "cookie"):
        assert name not in received["headers"]
    assert "sandbox" not in str(received["headers"])
    assert received["headers"]["anthropic-version"] == "2023-06-01"
    assert received["headers"]["authorization"] == f"Bearer {CANARY}"


async def test_a_stream_passes_through_as_it_comes(setup, relay_sessions, executor_sessions):
    arrivals: list[tuple[float, bytes]] = []
    async with (
        relay(relay_sessions, executor_sessions) as client,
        client.stream("POST", "/chat/stream", content=BODY, headers=bearer(setup.token)) as response,
    ):
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        async for chunk in response.aiter_raw():
            arrivals.append((time.monotonic(), chunk))
        ended = time.monotonic()

    assert b"".join(chunk for _, chunk in arrivals) == b"".join(CHUNKS)
    assert ended - arrivals[0][0] >= 0.4


async def test_a_redirect_is_returned_not_followed(setup, relay_sessions, executor_sessions):
    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.get("/redirect", headers=bearer(setup.token))

    assert (response.status_code, response.headers["location"]) == (302, "http://127.0.0.1:1/x")
    assert len(setup.upstream.received) == 1


async def refused(relay_sessions, executor_sessions, headers, path="/chat/completions", body=BODY, **kw):
    async with relay(relay_sessions, executor_sessions, **kw) as client:
        response = await client.post(path, content=body, headers=headers)
    return response.status_code, response.json()


async def test_no_token_or_a_token_of_another_key_is_invalid(setup, relay_sessions, executor_sessions):
    other = tokens.make(OTHER_KEY, setup.session_id)

    assert await refused(relay_sessions, executor_sessions, {}) == (401, {"error": "invalid_token"})
    assert await refused(relay_sessions, executor_sessions, bearer(other)) == (401, {"error": "invalid_token"})
    assert await refused(relay_sessions, executor_sessions, {"x-api-key": other}) == (401, {"error": "invalid_token"})
    assert setup.upstream.received == []


async def test_an_ended_session_is_refused(setup, relay_sessions, executor_sessions):
    token = tokens.make(KEY, await make_agent_session(await make_person("ended@example.com"), ended=True))

    assert await refused(relay_sessions, executor_sessions, bearer(token)) == (403, {"error": "session_ended"})


async def test_an_ended_session_is_served_while_its_write_up_runs(setup, relay_sessions, executor_sessions):
    await as_role(
        "UPDATE agent_sessions SET ended_at = now() WHERE id = :id RETURNING id", {"id": setup.session_id}
    )
    await make_write_up(setup.session_id, "failed")
    await make_write_up(await make_agent_session(await make_person("other@example.com")))  # another session's

    ended = (403, {"error": "session_ended"})
    assert await refused(relay_sessions, executor_sessions, bearer(setup.token)) == ended
    write_up_id = await make_write_up(setup.session_id)
    async with relay(relay_sessions, executor_sessions) as client:
        served = await client.post("/chat/completions", content=BODY, headers=bearer(setup.token))
    await as_role(
        "UPDATE agent_write_ups SET state = 'done', finished_at = now() WHERE id = :id RETURNING id",
        {"id": write_up_id},
    )

    assert served.status_code == 200
    assert await refused(relay_sessions, executor_sessions, bearer(setup.token)) == ended
    assert len(setup.upstream.received) == 1


async def test_a_disabled_person_is_refused(setup, relay_sessions, executor_sessions):
    person = await make_person("disabled@example.com", disabled=True)
    profile_id = await make_profile("other", api_base=setup.upstream.url, key=CANARY)
    token = tokens.make(KEY, await make_session(person, profile_id))

    assert await refused(relay_sessions, executor_sessions, bearer(token)) == (403, {"error": "person_disabled"})


async def test_a_session_without_a_profile_is_refused(setup, relay_sessions, executor_sessions):
    profile_id = await make_profile("other", api_base=setup.upstream.url, key=CANARY)
    token = tokens.make(KEY, await make_session(await make_person("gone@example.com"), profile_id))
    await as_role("DELETE FROM agent_profiles WHERE id = :id", {"id": profile_id})

    assert await refused(relay_sessions, executor_sessions, bearer(token)) == (409, {"error": "no_profile"})


async def test_a_profile_without_an_api_base_is_refused(setup, relay_sessions, executor_sessions):
    person = await make_person("nobase@example.com")
    token = tokens.make(KEY, await make_session(person, await make_profile("other", api_base=None, key=CANARY)))

    assert await refused(relay_sessions, executor_sessions, bearer(token)) == (409, {"error": "no_upstream"})


async def test_a_profile_without_a_key_is_refused(setup, relay_sessions, executor_sessions):
    person = await make_person("nokey@example.com")
    token = tokens.make(KEY, await make_session(person, await make_profile("other", api_base=setup.upstream.url)))

    assert await refused(relay_sessions, executor_sessions, bearer(token)) == (409, {"error": "no_key"})


async def test_a_bad_path_is_refused(setup, relay_sessions, executor_sessions):
    answer = await refused(relay_sessions, executor_sessions, bearer(setup.token), path="/chat%2Fcompletions")

    assert answer == (400, {"error": "bad_path"})
    assert setup.upstream.received == []


async def test_a_body_past_the_limit_is_refused(setup, relay_sessions, executor_sessions):
    body = b"x" * (1024 * 1024 + 1)

    answer = await refused(
        relay_sessions, executor_sessions, bearer(setup.token), body=body, settings={"relay_max_body_mb": 1}
    )

    assert answer == (413, {"error": "too_large"})
    assert setup.upstream.received == []


async def test_a_closed_port_is_unreachable(vault_door, relay_sessions, executor_sessions):
    person = await make_person("closed@example.com")
    token = tokens.make(KEY, await make_session(person, await make_profile(api_base="http://127.0.0.1:1", key=CANARY)))

    answer = await refused(relay_sessions, executor_sessions, bearer(token))

    assert answer == (502, {"error": "upstream_unreachable"})


async def test_a_provider_slower_than_the_timeout_is_a_timeout(setup, relay_sessions, executor_sessions):
    answer = await refused(
        relay_sessions,
        executor_sessions,
        bearer(setup.token),
        path="/slow",
        settings={"relay_upstream_timeout_seconds": 1},
    )

    assert answer == (504, {"error": "upstream_timeout"})


async def test_a_vault_door_that_does_not_answer_is_vault_unavailable(setup, relay_sessions, executor_sessions):
    keys = KeyCache(door=refusing_door)

    answer = await refused(relay_sessions, executor_sessions, bearer(setup.token), keys=keys)

    assert answer == (503, {"error": "vault_unavailable"})
    assert setup.upstream.received == []


async def test_a_localhost_api_base_is_not_allowed_under_the_default_guard(
    vault_door, upstream, relay_sessions, executor_sessions
):
    port = upstream.url.rsplit(":", 1)[1]
    person = await make_person("local@example.com")
    profile_id = await make_profile(api_base=f"http://localhost:{port}/v1", key=CANARY)
    token = tokens.make(KEY, await make_session(person, profile_id))

    answer = await refused(relay_sessions, executor_sessions, bearer(token), guard=None)

    assert answer == (409, {"error": "upstream_not_allowed"})
    assert upstream.received == []


async def test_refused_tokens_are_audited_without_what_was_sent(setup, relay_sessions, executor_sessions):
    other = tokens.make(OTHER_KEY, setup.session_id)
    ended = tokens.make(KEY, await make_agent_session(await make_person("ended@example.com"), ended=True))

    for headers in ({}, bearer(other), {"x-api-key": ended}):
        await refused(relay_sessions, executor_sessions, headers)

    denied = await events("relay.access_denied")
    assert [(e.actor_type, e.actor_name, e.result) for e in denied] == [("system", "relay", "failure")] * 3
    assert [e.result_detail for e in denied] == [
        {"reason": "invalid_token"},
        {"reason": "invalid_token"},
        {"reason": "session_ended"},
    ]
    assert all(str(e.source_ip) == "127.0.0.1" for e in denied)
    rows = await audit_rows()
    for sent in (other, ended, "body-canary"):
        assert all(sent not in row for row in rows)


async def test_the_relay_logs_no_body_header_or_query(setup, relay_sessions, executor_sessions, caplog):
    caplog.set_level(logging.DEBUG)
    headers = {**bearer(setup.token), "x-trace": "header-canary"}

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/chat/completions?q=query-canary", content=BODY, headers=headers)

    assert response.status_code == 200
    relay_lines = [r.getMessage() for r in caplog.records if r.name == "app.relay"]
    assert relay_lines == [
        f"relay session={setup.session_id} family=openai_chat: no usage read",
        f"relay session={setup.session_id} method=POST status=200 sent={len(BODY)} received={len(response.content)}",
    ]
    for secret in ("header-canary", "query-canary", "body-canary", setup.token, CANARY):
        assert secret not in caplog.text


async def test_health_answers_ok(vault_door, relay_sessions, executor_sessions):
    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.get("/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
