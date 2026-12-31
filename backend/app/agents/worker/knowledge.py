"""What the knowledge base knows about a person's message, asked of the gateway's recall before the agent starts, with
the worker's own token. It is a hint: a gateway that refuses, fails, answers something else or takes too long costs the
turn nothing but that hint. Nothing here logs the message or an entry: the one warning names the session and why."""

import asyncio
import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.agents import gateway_client
from app.agents.models import KNOWLEDGE_GIVEN
from app.core.config import Settings
from app.gateway import tokens

logger = logging.getLogger(__name__)

RECALL_SECONDS = 8.0
# What recall takes at most: characters of a message, and entries given before.
MAX_MESSAGE = 8000
MAX_GIVEN_BEFORE = 200


def _arguments(transcript: Sequence[tuple[int, str, Any]]) -> dict[str, Any]:
    """recall's arguments for the person's last message: its text and evidence, the evidence's servers, and what the
    session was given before, each entry in the version given last."""
    rows = sorted(transcript, key=lambda row: row[0])
    message = [content for _seq, role, content in rows if role == "user"][-1]
    evidence = message.get("evidence") or []
    parts = [message["text"], *(f"{piece['label']}\n{piece['text']}" for piece in evidence)]
    given: dict[str, int] = {}
    for _seq, role, content in rows:
        if role == "system" and content.get("event") == KNOWLEDGE_GIVEN:
            for entry in content["entries"]:
                given.pop(entry["entry_id"], None)  # the last given comes last: the oldest are left out first
                given[entry["entry_id"]] = entry["version"]
    return {
        "message": "\n\n".join(parts)[:MAX_MESSAGE],
        "servers": list(dict.fromkeys(piece["server_id"] for piece in evidence)),
        "given": [{"entry_id": key, "version": version} for key, version in given.items()][-MAX_GIVEN_BEFORE:],
    }


def _entries(answer: Any) -> list[dict[str, Any]] | None:
    """The answer's entries, or None for an answer of another shape."""
    entries = answer.get("entries") if isinstance(answer, dict) else None
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        if not isinstance(entry.get("entry_id"), str) or not isinstance(entry.get("version"), int):
            return None
    return entries


async def ask(
    settings: Settings, session_id: UUID, transcript: Sequence[tuple[int, str, Any]]
) -> list[dict[str, Any]] | None:
    """The entries recall finds for the transcript's last message, or None when it could not be asked."""
    token = tokens.make(settings.gateway_session_key or "", session_id, "platform")
    arguments = _arguments(transcript)
    try:
        async with asyncio.timeout(RECALL_SECONDS), gateway_client.connect(settings.gateway_url, token) as gateway:
            told = await gateway.call("recall", arguments)
    except TimeoutError:
        return _nothing(session_id, "timeout")
    except gateway_client.GatewayUnavailable:
        return _nothing(session_id, "gateway_unavailable")
    except ValueError:  # the answer is not one text
        return _nothing(session_id, "bad_answer")
    if told.is_error:
        reason = told.answer.get("error") if isinstance(told.answer, dict) else None
        return _nothing(session_id, reason if isinstance(reason, str) else "error")
    entries = _entries(told.answer)
    return _nothing(session_id, "bad_answer") if entries is None else entries


def _nothing(session_id: UUID, reason: str) -> None:
    logger.warning("nothing was recalled session=%s reason=%s", session_id, reason)
