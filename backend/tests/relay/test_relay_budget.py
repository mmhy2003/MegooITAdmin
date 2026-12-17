"""The relay's token budget (MITA-55): a session whose usage count has reached its profile's budget is refused, and so
is, while there is a budget, a generating request to an API the relay cannot count. A streaming Chat Completions
request gets the option that makes the provider send its usage, and the provider is asked for an uncompressed answer
so the relay can read it."""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

import httpx
import pytest
from agents_helpers import make_profile, make_session
from conftest import owner_session
from gateway_helpers import make_person, running
from relay_helpers import ANSWERS, KEY, Upstream, relay_app
from sqlalchemy import text

from app.relay import tokens, usage_count

CANARY = "sk-canary-relay-budget-81c2"
BUDGET = 1000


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


async def _setup(upstream: Upstream, token_budget: int | None) -> Setup:
    person = await make_person("budget@example.com")
    profile_id = await make_profile(api_base=upstream.url + "/v1", key=CANARY, token_budget=token_budget)
    session_id = await make_session(person, profile_id)
    return Setup(upstream, session_id, tokens.make(KEY, session_id))


async def _use(session_id: UUID, input_tokens: int, output_tokens: int) -> None:
    async with owner_session() as session:
        await session.execute(
            text(
                "INSERT INTO agent_session_usage (session_id, input_tokens, output_tokens)"
                " VALUES (:id, :input, :output)"
            ),
            {"id": session_id, "input": input_tokens, "output": output_tokens},
        )
        await session.commit()


@asynccontextmanager
async def relay(relay_sessions, executor_sessions):
    async with (
        running(relay_app(relay_sessions, executor_sessions)) as url,
        httpx.AsyncClient(base_url=url, timeout=30) as client,
    ):
        yield client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_at_the_budget_a_request_is_refused_token_budget(vault_door, upstream, relay_sessions, executor_sessions):
    setup = await _setup(upstream, BUDGET)
    await _use(setup.session_id, 600, 400)

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/chat/completions", content=b'{"model": "m"}', headers=bearer(setup.token))

    assert (response.status_code, response.json()) == (409, {"error": "token_budget"})
    assert upstream.received == []


async def test_below_the_budget_a_request_passes(vault_door, upstream, relay_sessions, executor_sessions):
    setup = await _setup(upstream, BUDGET)
    await _use(setup.session_id, 600, 399)

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/chat/completions", content=b'{"model": "m"}', headers=bearer(setup.token))

    assert response.status_code == 200
    assert len(upstream.received) == 1


async def test_with_a_budget_an_uncounted_api_is_refused(vault_door, upstream, relay_sessions, executor_sessions):
    setup = await _setup(upstream, BUDGET)

    async with relay(relay_sessions, executor_sessions) as client:
        generate = await client.post(
            "/v1beta/models/x:generateContent", content=b'{"contents": []}', headers=bearer(setup.token)
        )
        models = await client.get("/v1/models", headers=bearer(setup.token))
        counted = await client.post("/v1/messages/count_tokens", content=b"{}", headers=bearer(setup.token))

    assert (generate.status_code, generate.json()) == (409, {"error": "uncounted_api"})
    assert (models.status_code, counted.status_code) == (200, 200)
    assert [received["path"] for received in upstream.received] == ["/v1/v1/models", "/v1/v1/messages/count_tokens"]


async def test_without_a_budget_everything_passes(vault_door, upstream, relay_sessions, executor_sessions):
    setup = await _setup(upstream, None)
    await _use(setup.session_id, 10_000_000, 10_000_000)

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post(
            "/v1beta/models/x:generateContent", content=b'{"contents": []}', headers=bearer(setup.token)
        )

    assert response.status_code == 200
    assert len(upstream.received) == 1


async def test_a_streaming_chat_request_gets_the_usage_option_only(
    vault_door, upstream, relay_sessions, executor_sessions
):
    setup = await _setup(upstream, BUDGET)
    upstream.answers["completions"] = ANSWERS["completions"]
    streaming = b'{"model": "m", "stream": true, "stream_options": {"other": 1}}'
    plain = b'{"model":  "m", "stream": false}'
    not_json = b"not json {"

    async with relay(relay_sessions, executor_sessions) as client:
        streamed = await client.post("/chat/completions", content=streaming, headers=bearer(setup.token))
        for body in (plain, not_json):
            await client.post("/chat/completions", content=body, headers=bearer(setup.token))

    assert streamed.headers["content-type"].startswith("text/event-stream")
    assert streamed.content == b"".join(ANSWERS["completions"][1])
    first, second, third = upstream.received
    assert json.loads(first["body"]) == {
        "model": "m",
        "stream": True,
        "stream_options": {"other": 1, "include_usage": True},
    }
    assert (second["body"], third["body"]) == (plain, not_json)


async def test_accept_encoding_is_not_passed_on(vault_door, upstream, relay_sessions, executor_sessions):
    setup = await _setup(upstream, BUDGET)

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post(
            "/chat/completions",
            content=b'{"model": "m"}',
            headers={**bearer(setup.token), "Accept-Encoding": "gzip"},
        )

    assert response.status_code == 200
    [received] = upstream.received
    assert received["headers"]["accept-encoding"] == "identity"


async def test_the_usage_count_adds_each_answer_through_the_relay_role(vault_door, upstream, relay_sessions):
    setup = await _setup(upstream, BUDGET)

    async with relay_sessions() as db:
        assert await usage_count.tokens_used(db, setup.session_id) == 0
        await usage_count.add(db, setup.session_id, 11, 7)
        await usage_count.add(db, setup.session_id, 20, 3)
        assert await usage_count.tokens_used(db, setup.session_id) == 41
