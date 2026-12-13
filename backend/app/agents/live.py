"""The live channel of an agent session on Valkey. The worker publishes the partial reply as it is written, and the API
and the worker publish "changed" when a session's rows or proposals change, so the session socket looks at once. A
message is only a hint: the socket reads the rows from the database, and a lost message costs a later look."""

import asyncio
import json
import logging
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from valkey.asyncio import Valkey
from valkey.exceptions import ValkeyError

from app.core.config import Settings
from app.core.valkey import valkey_client

logger = logging.getLogger(__name__)

PREFIX = "megooitadmin:agent:live:"
# How often a partial reply is published at most: its pieces are gathered in between.
GATHER_SECONDS = 0.1
TEXT_LIMIT = 65536


def channel(session_id: UUID) -> str:
    return f"{PREFIX}{session_id}"


class LiveMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v: Literal[1]
    type: Literal["changed", "text"]
    text: str | None = Field(default=None, max_length=TEXT_LIMIT)

    @model_validator(mode="after")
    def _text_only_with_text(self) -> Self:
        if (self.text is not None) != (self.type == "text"):
            raise ValueError("text is set exactly when type is text")
        return self


def _encoded(message: LiveMessage) -> str:
    return json.dumps(message.model_dump(exclude_none=True), separators=(",", ":"))


def decode(data: bytes | str) -> LiveMessage | None:
    """None, with a warning naming no content, for a message that does not fit."""
    try:
        return LiveMessage.model_validate_json(data)
    except ValidationError:
        logger.warning("agent live: dropped a message that does not fit")
        return None


class Live:
    """Publishes on a session's channel with a client the caller owns. A failed publish is logged by its class and
    changes nothing else."""

    def __init__(self, client: Valkey) -> None:
        self._client = client

    async def changed(self, session_id: UUID) -> None:
        await self._publish(session_id, LiveMessage(v=1, type="changed"))

    async def text(self, session_id: UUID, text: str) -> None:
        """A text longer than TEXT_LIMIT goes out in several messages."""
        for start in range(0, len(text), TEXT_LIMIT):
            await self._publish(session_id, LiveMessage(v=1, type="text", text=text[start : start + TEXT_LIMIT]))

    async def _publish(self, session_id: UUID, message: LiveMessage) -> None:
        try:
            await self._client.publish(channel(session_id), _encoded(message))
        except (ValkeyError, OSError) as error:
            # The error's message can hold the URL: its class only.
            logger.warning("agent live: publish failed (%s)", type(error).__name__)


class TextGatherer:
    """Gathers the pieces of a partial reply and publishes them at most every GATHER_SECONDS: the first piece of a
    batch starts a timer task that publishes the batch; flush() publishes what waits at once and cancels the timer."""

    def __init__(self, live: Live | None, session_id: UUID, *, every: float = GATHER_SECONDS) -> None:
        self._live = live
        self._session_id = session_id
        self._every = every
        self._pieces: list[str] = []
        # The timer while it sleeps: cancelling it then never cuts a publish short.
        self._timer: asyncio.Task[None] | None = None
        # Every timer task until it is done, which keeps it from being collected and lets flush() wait for a publish
        # under way, so the batches go out in order.
        self._tasks: set[asyncio.Task[None]] = set()
        # One publish at a time, each taking the pieces once it holds the lock: a slow publish never lets a later
        # batch overtake it.
        self._publishing = asyncio.Lock()

    async def add(self, text: str) -> None:
        if self._live is None or not text:
            return
        self._pieces.append(text)
        if self._timer is None:
            self._timer = asyncio.create_task(self._publish_later())
            self._tasks.add(self._timer)
            self._timer.add_done_callback(self._tasks.discard)

    async def flush(self) -> None:
        await self._stop_timer()
        await self._publish()

    async def close(self) -> None:
        """Cancels the timer and publishes nothing."""
        self._pieces = []
        await self._stop_timer()

    async def _publish_later(self) -> None:
        await asyncio.sleep(self._every)
        self._timer = None
        await self._publish()

    async def _publish(self) -> None:
        if self._live is None:
            return
        async with self._publishing:
            if not self._pieces:
                return
            text, self._pieces = "".join(self._pieces), []
            await self._live.text(self._session_id, text)

    async def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._tasks:
            await asyncio.wait(set(self._tasks))


async def changed(session_id: UUID, settings: Settings | None = None) -> None:
    """The API's "look now", with a client of its own, as queue.push does. Never raises."""
    try:
        client = valkey_client(settings)
    except RuntimeError as error:
        logger.warning("agent live: publish failed (%s)", type(error).__name__)
        return
    try:
        await Live(client).changed(session_id)
    finally:
        await client.aclose()
