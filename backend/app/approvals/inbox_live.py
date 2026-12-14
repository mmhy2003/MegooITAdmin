"""The hint channel of the approvals inbox on Valkey. The gateway, the API and the sweeper publish "changed" after each
commit that makes, decides, edits or expires a proposal, so every inbox socket looks at once. A message carries no
data about any proposal: the socket reads the database, and a lost message costs a later look."""

import json
import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from valkey.exceptions import ValkeyError

from app.core.config import Settings
from app.core.valkey import valkey_client

logger = logging.getLogger(__name__)

CHANNEL = "megooitadmin:approvals:live"


class InboxHint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v: Literal[1]
    type: Literal["changed"]


def decode(data: bytes | str) -> InboxHint | None:
    """None, with a warning naming no content, for a message that does not fit."""
    try:
        return InboxHint.model_validate_json(data)
    except ValidationError:
        logger.warning("approvals live: dropped a message that does not fit")
        return None


async def changed(settings: Settings | None = None) -> None:
    """Publishes the hint with a client of its own, as app.agents.live.changed does. Never raises."""
    try:
        client = valkey_client(settings)
    except (RuntimeError, ValkeyError, OSError) as error:
        # The error's message can hold the URL: its class only.
        logger.warning("approvals live: publish failed (%s)", type(error).__name__)
        return
    try:
        await client.publish(CHANNEL, json.dumps(InboxHint(v=1, type="changed").model_dump(), separators=(",", ":")))
    except (ValkeyError, OSError) as error:
        logger.warning("approvals live: publish failed (%s)", type(error).__name__)
    finally:
        await client.aclose()
