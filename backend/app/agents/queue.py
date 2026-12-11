"""The Valkey list of owed turns. The API pushes a session's ID after it writes a person's message or a stop; the worker
pops it. The list only wakes the worker sooner: its scan finds an owed turn whose push was lost."""

import logging
from uuid import UUID

from valkey.asyncio import Valkey
from valkey.exceptions import ValkeyError

from app.core.config import Settings
from app.core.valkey import valkey_client

logger = logging.getLogger(__name__)

QUEUE = "megooitadmin:agent:turns"
# How long a pop waits: under the client's socket timeout (5 s by default), which would end a longer wait with
# TimeoutError instead of None.
BLOCK_SECONDS = 2


async def push(session_id: UUID, settings: Settings | None = None) -> bool:
    """Pushes the session's ID; False when Valkey is not set up or fails. The log names the error's class only: its
    message can hold the URL."""
    try:
        client = valkey_client(settings)
    except RuntimeError as error:
        logger.warning("agent queue: push failed (%s)", type(error).__name__)
        return False
    try:
        await client.lpush(QUEUE, str(session_id))
        return True
    except (ValkeyError, OSError) as error:
        logger.warning("agent queue: push failed (%s)", type(error).__name__)
        return False
    finally:
        await client.aclose()


async def pop(client: Valkey, timeout: int = BLOCK_SECONDS) -> UUID | None:
    """The oldest pushed session ID, waiting up to `timeout` seconds; None when none comes, or the item is no ID."""
    item = await client.brpop([QUEUE], timeout=timeout)
    if item is None:
        return None
    try:
        return UUID(item[1].decode() if isinstance(item[1], bytes) else item[1])
    except ValueError:
        logger.warning("agent queue: dropped an item that is not a session ID")
        return None
