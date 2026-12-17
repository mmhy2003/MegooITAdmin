"""The relay's usage count (MITA-55): each 2xx answer of an API family it can read adds its tokens to the session's
count, before the answer's last bytes reach the sandbox. An answer broken off counts what was read; an answer without
usage, an error and a GET count nothing, and a count that cannot be written is logged without failing the answer."""

import asyncio
import logging
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
import pytest
from agents_helpers import make_profile, make_session
from conftest import owner_session
from gateway_helpers import make_person, running
from relay_helpers import ANSWERS, KEY, Upstream, relay_app
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.relay import tokens, usage_count

CANARY = "sk-canary-relay-counting-5d1e"

MESSAGE_START = (
    b'event: message_start\ndata: {"type": "message_start", "message": {"usage": {"input_tokens": 11, '
    b'"cache_creation_input_tokens": 2, "cache_read_input_tokens": 3, "output_tokens": 1}}}\n\n'
)
MESSAGE_STOP = b'event: message_stop\ndata: {"type": "message_stop"}\n\n'


def _delta(output_tokens: int) -> bytes:
    return (
        b'event: message_delta\ndata: {"type": "message_delta", "usage": {"output_tokens": %d}}\n\n' % output_tokens
    )


@pytest.fixture
async def upstream():
    provider = Upstream()
    async with provider.serving() as url:
        provider.url = url
        yield provider


async def _token(upstream: Upstream) -> tuple[UUID, str]:
    person = await make_person("counting@example.com")
    profile_id = await make_profile(api_base=upstream.url + "/v1", key=CANARY)
    session_id = await make_session(person, profile_id)
    return session_id, tokens.make(KEY, session_id)


async def _count(session_id: UUID) -> tuple[int, int] | None:
    """The session's usage count as (input, output), read as the owner, or None without a row."""
    async with owner_session() as session:
        row = (
            await session.execute(
                text("SELECT input_tokens, output_tokens FROM agent_session_usage WHERE session_id = :id"),
                {"id": session_id},
            )
        ).first()
    return None if row is None else (row[0], row[1])


@asynccontextmanager
async def relay(relay_sessions, executor_sessions):
    async with (
        running(relay_app(relay_sessions, executor_sessions)) as url,
        httpx.AsyncClient(base_url=url, timeout=30) as client,
    ):
        yield client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_each_family_grows_the_count(vault_door, upstream, relay_sessions, executor_sessions):
    session_id, token = await _token(upstream)
    upstream.answers["messages"] = ("text/event-stream", [MESSAGE_START, _delta(7), MESSAGE_STOP])
    upstream.answers["completions"] = ANSWERS["completions"]
    upstream.answers["responses"] = ("application/json", [b'{"usage": {"input_tokens": 5, "output_tokens": 3}}'])

    async with relay(relay_sessions, executor_sessions) as client:
        for path in ("/v1/messages", "/v1/chat/completions", "/v1/responses"):
            response = await client.post(path, content=b'{"model": "m", "stream": true}', headers=bearer(token))
            assert response.status_code == 200

    assert await _count(session_id) == (16 + 11 + 5, 7 + 7 + 3)


async def test_the_count_is_written_before_the_last_bytes_arrive(
    vault_door, upstream, relay_sessions, executor_sessions, monkeypatch
):
    session_id, token = await _token(upstream)
    upstream.answers["messages"] = ("text/event-stream", [MESSAGE_START, _delta(7), 0.5, MESSAGE_STOP])
    events: list[str] = []
    add = usage_count.add

    async def slow_add(*args, **kw):
        # A slow write: without the hold-back, the last bytes would reach the client before it ends.
        await asyncio.sleep(0.3)
        await add(*args, **kw)
        events.append("written")

    monkeypatch.setattr("app.relay.usage_count.add", slow_add)

    async with relay(relay_sessions, executor_sessions) as client:
        async with client.stream("POST", "/v1/messages", content=b'{"model": "m"}', headers=bearer(token)) as answer:
            body = b""
            async for chunk in answer.aiter_raw():
                body += chunk
                if body.endswith(MESSAGE_STOP):
                    events.append("last bytes")
            count = await _count(session_id)

    assert events == ["written", "last bytes"]
    assert count == (16, 7)


async def test_an_answer_with_no_usage_counts_nothing_and_logs_the_family(
    vault_door, upstream, relay_sessions, executor_sessions, caplog
):
    caplog.set_level(logging.WARNING, logger="app.relay")
    session_id, token = await _token(upstream)
    upstream.answers["completions"] = (
        "text/event-stream",
        [b'data: {"choices": [{"delta": {"content": "body-text-4f1a"}}]}\n\n', b"data: [DONE]\n\n"],
    )

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/v1/chat/completions", content=b'{"model": "m"}', headers=bearer(token))

    assert response.status_code == 200
    assert "family=openai_chat" in caplog.text
    assert "body-text-4f1a" not in caplog.text
    assert await _count(session_id) is None


async def test_an_error_status_counts_nothing(vault_door, upstream, relay_sessions, executor_sessions):
    session_id, token = await _token(upstream)
    upstream.answers["responses"] = (
        "application/json",
        [b'{"usage": {"input_tokens": 5, "output_tokens": 3}}'],
        400,
    )

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/v1/responses", content=b'{"model": "m"}', headers=bearer(token))

    assert response.status_code == 400
    assert await _count(session_id) is None


async def test_a_broken_off_answer_counts_what_was_read(vault_door, upstream, relay_sessions, executor_sessions):
    session_id, token = await _token(upstream)
    upstream.answers["messages"] = ("text/event-stream", [MESSAGE_START, _delta(5), 3.0, _delta(9), MESSAGE_STOP])

    async with relay(relay_sessions, executor_sessions) as client:
        async with client.stream("POST", "/v1/messages", content=b'{"model": "m"}', headers=bearer(token)) as answer:
            async for _chunk in answer.aiter_raw():
                break
        # The relay has read message_start and the first delta; the rest comes after the pause.
        count = None
        for _ in range(100):
            count = await _count(session_id)
            if count is not None:
                break
            await asyncio.sleep(0.02)

    assert count == (16, 5)


async def test_a_get_counts_nothing(vault_door, upstream, relay_sessions, executor_sessions):
    session_id, token = await _token(upstream)

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.get("/v1/messages", headers=bearer(token))

    assert response.status_code == 200
    assert await _count(session_id) is None


async def test_a_count_that_cannot_be_written_is_logged_and_the_answer_still_arrives(
    vault_door, upstream, relay_sessions, executor_sessions, caplog, monkeypatch
):
    caplog.set_level(logging.WARNING, logger="app.relay")

    async def broken(*_args, **_kw):
        raise SQLAlchemyError("down")

    monkeypatch.setattr("app.relay.usage_count.add", broken)
    session_id, token = await _token(upstream)
    upstream.answers["messages"] = ("text/event-stream", [MESSAGE_START, _delta(7), MESSAGE_STOP])

    async with relay(relay_sessions, executor_sessions) as client:
        response = await client.post("/v1/messages", content=b'{"model": "m"}', headers=bearer(token))

    assert response.status_code == 200
    assert response.content == MESSAGE_START + _delta(7) + MESSAGE_STOP
    assert "the usage count could not be written" in caplog.text
    assert await _count(session_id) is None
