"""The live channel of an agent session: the worker publishes the partial reply and the API a "changed" note."""

import asyncio
import json
import logging
from uuid import uuid4

import pytest
from valkey.exceptions import ValkeyError

from app.agents import live
from app.core.config import get_settings
from app.core.valkey import valkey_client


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


@pytest.fixture
async def listen(client):
    """Subscribes to a session's channel; `received()` answers the messages published on it so far, decoded."""
    pubsubs = []

    async def subscribe(session_id):
        pubsub = client.pubsub()
        pubsubs.append(pubsub)
        await pubsub.subscribe(live.channel(session_id))
        await pubsub.get_message(timeout=1.0)  # the subscribe confirmation

        async def received(wait: float = 0.3) -> list[dict]:
            messages = []
            while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=wait)) is not None:
                messages.append(json.loads(message["data"]))
            return messages

        return received

    yield subscribe
    for pubsub in pubsubs:
        await pubsub.aclose()


def test_a_sessions_channel_carries_its_id():
    session_id = uuid4()
    assert live.channel(session_id) == f"megooitadmin:agent:live:{session_id}"


async def test_changed_publishes_only_the_note(client, listen):
    session_id = uuid4()
    received = await listen(session_id)
    await live.Live(client).changed(session_id)
    assert await received() == [{"v": 1, "type": "changed"}]


async def test_text_publishes_the_text(client, listen):
    session_id = uuid4()
    received = await listen(session_id)
    await live.Live(client).text(session_id, "The disk is ")
    assert await received() == [{"v": 1, "type": "text", "text": "The disk is "}]


async def test_quick_pieces_go_out_as_one_message(client, listen):
    session_id = uuid4()
    received = await listen(session_id)
    gatherer = live.TextGatherer(live.Live(client), session_id, every=0.05)
    for piece in ("The ", "disk ", "is fine."):
        await gatherer.add(piece)
    await asyncio.sleep(0.15)
    assert await received() == [{"v": 1, "type": "text", "text": "The disk is fine."}]
    await gatherer.close()


async def test_flush_publishes_at_once_and_the_timer_publishes_nothing_more(client, listen):
    session_id = uuid4()
    received = await listen(session_id)
    gatherer = live.TextGatherer(live.Live(client), session_id, every=10)
    await gatherer.add("The disk ")
    await gatherer.add("is fine.")
    await gatherer.flush()
    assert await received() == [{"v": 1, "type": "text", "text": "The disk is fine."}]
    await gatherer.flush()
    assert await received() == []


async def test_close_publishes_nothing(client, listen):
    session_id = uuid4()
    received = await listen(session_id)
    gatherer = live.TextGatherer(live.Live(client), session_id, every=0.05)
    await gatherer.add("The disk ")
    await gatherer.close()
    await asyncio.sleep(0.1)
    assert await received() == []


async def test_a_gatherer_without_a_live_publishes_nothing_and_raises_nothing():
    gatherer = live.TextGatherer(None, uuid4(), every=0.01)
    await gatherer.add("The disk ")
    await gatherer.flush()
    await gatherer.add("is fine.")
    await gatherer.close()


class SlowFirstClient:
    """Its first publish takes long; it records each publish as it ends."""

    def __init__(self) -> None:
        self.published: list[str] = []

    async def publish(self, channel, data):
        if not self.published and not getattr(self, "_slow", False):
            self._slow = True
            await asyncio.sleep(0.3)
        self.published.append(live.decode(data).text)


async def test_batches_go_out_in_order_when_a_publish_is_slow():
    client = SlowFirstClient()
    gatherer = live.TextGatherer(live.Live(client), uuid4(), every=0.01)
    await gatherer.add("The disk ")
    await asyncio.sleep(0.05)  # the first batch's publish is under way
    await gatherer.add("is ")
    await asyncio.sleep(0.05)  # the second batch's timer has fired and waits for the first publish
    await gatherer.add("fine.")
    await gatherer.flush()
    assert client.published == ["The disk ", "is fine."]


class FailingClient:
    async def publish(self, channel, data):
        raise ValkeyError("valkey://user:hunter2@valkey:6379/0 is down; text The disk")


async def test_a_failed_publish_is_logged_by_its_class_and_raises_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger="app.agents.live"):
        await live.Live(FailingClient()).text(uuid4(), "The disk is fine.")
    (record,) = caplog.records
    assert "ValkeyError" in record.getMessage()
    assert "hunter2" not in caplog.text and "disk" not in caplog.text


@pytest.mark.parametrize(
    "data",
    [
        b'{"v":2,"type":"changed"}',
        b'{"v":1,"type":"text"}',
        b'{"v":1,"type":"changed","text":"The disk"}',
        b'{"v":1,"type":"changed","extra":1}',
        b"not json",
    ],
)
def test_a_message_that_does_not_fit_decodes_to_none(data, caplog):
    with caplog.at_level(logging.WARNING, logger="app.agents.live"):
        assert live.decode(data) is None
    assert "disk" not in caplog.text


def test_a_message_that_fits_decodes():
    assert live.decode('{"v":1,"type":"text","text":"The disk"}') == live.LiveMessage(v=1, type="text", text="The disk")
    assert live.decode(b'{"v":1,"type":"changed"}') == live.LiveMessage(v=1, type="changed")


async def test_changed_without_valkey_returns_quietly(caplog):
    settings = get_settings().model_copy(update={"valkey_url": None})
    with caplog.at_level(logging.WARNING, logger="app.agents.live"):
        await live.changed(uuid4(), settings)
    assert "RuntimeError" in caplog.text


async def test_changed_on_its_own_client_publishes_the_note(listen):
    session_id = uuid4()
    received = await listen(session_id)
    await live.changed(session_id)
    assert await received() == [{"v": 1, "type": "changed"}]


async def test_a_text_over_the_limit_goes_out_in_pieces_that_fit(client, listen):
    session_id = uuid4()
    received = await listen(session_id)
    text = "a" * live.TEXT_LIMIT + "b"
    await live.Live(client).text(session_id, text)
    assert await received() == [
        {"v": 1, "type": "text", "text": "a" * live.TEXT_LIMIT},
        {"v": 1, "type": "text", "text": "b"},
    ]
