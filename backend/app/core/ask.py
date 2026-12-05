"""Asking a worker over Valkey pub/sub: subscribe to the request's own channel, publish the request, wait for the
answer that carries the request's id. Shared by the log listings and the process listings."""

import asyncio

from pydantic import BaseModel, TypeAdapter, ValidationError
from valkey.exceptions import ValkeyError

from app.core.valkey import valkey_client

CONFIRM_TIMEOUT = 5.0  # seconds Valkey has to confirm the subscription


async def ask[T](
    requests: str, channel: str, request: BaseModel, answers: TypeAdapter[T], *, request_id: str, timeout: float
) -> T | None:
    """The first message on `channel` that validates as `answers` and whose request_id is `request_id`; None when
    Valkey fails, nobody receives the request, or no answer comes within `timeout`."""
    try:
        client = valkey_client()
    except RuntimeError:
        return None
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(channel)
        async with asyncio.timeout(CONFIRM_TIMEOUT):
            while (message := await pubsub.get_message(timeout=1.0)) is None or message["type"] != "subscribe":
                pass
        if await client.publish(requests, request.model_dump_json()) == 0:
            return None
        async with asyncio.timeout(timeout):
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message is None:
                    continue
                try:
                    answer = answers.validate_json(message["data"])
                except ValidationError:
                    continue
                if answer.request_id == request_id:
                    return answer
    except (ValkeyError, OSError, TimeoutError):
        return None
    finally:
        await pubsub.aclose()
        await client.aclose()
