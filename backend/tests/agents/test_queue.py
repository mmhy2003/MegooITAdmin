"""The Valkey list of owed turns: the API pushes a session's ID, the worker pops it."""

import logging
from uuid import uuid4

import pytest

from app.agents import queue
from app.core.config import get_settings
from app.core.valkey import valkey_client


@pytest.fixture
async def client():
    client = valkey_client()
    await client.delete(queue.QUEUE)
    yield client
    await client.delete(queue.QUEUE)
    await client.aclose()


async def test_a_pushed_id_pops_back(client):
    session_id = uuid4()
    assert await queue.push(session_id) is True
    assert await queue.pop(client, timeout=1) == session_id


async def test_two_pushes_pop_in_order(client):
    first, second = uuid4(), uuid4()
    await queue.push(first)
    await queue.push(second)
    assert await queue.pop(client, timeout=1) == first
    assert await queue.pop(client, timeout=1) == second


async def test_an_empty_list_pops_none_after_the_timeout(client):
    assert await queue.pop(client, timeout=1) is None


async def test_an_empty_list_pops_none_after_the_default_wait_within_the_clients_read_timeout(client):
    # The client gives up reading after its socket timeout (5 s by default): a wait as long as that raises
    # TimeoutError instead of answering None, and the pop loop would never wake for a push.
    assert queue.BLOCK_SECONDS < client.connection_pool.connection_kwargs.get("socket_timeout", 5)
    assert await queue.pop(client) is None


async def test_an_item_that_is_no_id_is_dropped(client, caplog):
    session_id = uuid4()
    await client.lpush(queue.QUEUE, "not-an-id")
    await queue.push(session_id)
    with caplog.at_level(logging.WARNING, logger="app.agents.queue"):
        assert await queue.pop(client, timeout=1) is None
    assert "not-an-id" not in caplog.text
    assert "agent queue" in caplog.text
    assert await queue.pop(client, timeout=1) == session_id


async def test_without_valkey_a_push_fails_and_logs_no_url(caplog):
    settings = get_settings().model_copy(update={"valkey_url": None})
    with caplog.at_level(logging.WARNING, logger="app.agents.queue"):
        assert await queue.push(uuid4(), settings) is False
    assert "agent queue: push failed (RuntimeError)" in caplog.text
    assert "valkey://" not in caplog.text


async def test_an_unreachable_valkey_fails_the_push_and_logs_no_url(caplog):
    settings = get_settings().model_copy(update={"valkey_url": "valkey://127.0.0.1:1/0"})
    with caplog.at_level(logging.WARNING, logger="app.agents.queue"):
        assert await queue.push(uuid4(), settings) is False
    assert "agent queue: push failed" in caplog.text
    assert "127.0.0.1" not in caplog.text
