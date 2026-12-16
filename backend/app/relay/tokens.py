"""Relay tokens: what a sandbox sends to the model relay where a provider's API key would go.

A token is the agent session's ID and an HMAC-SHA-256 of it made with RELAY_SESSION_KEY, a key of its own: a gateway
token is never a relay token, nor the other way round. Nothing is stored: the relay checks the MAC, then reads the
agent session's row. The worker makes the token; the launcher only checks its shape.
"""

import hashlib
import hmac
import re
from uuid import UUID

from app.core.config import Settings

PREFIX = b"megooitadmin.relay.session.v1:"
MIN_KEY = 32

SHAPE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.[0-9a-f]{64}")


def _mac(key: str, session_id: str) -> str:
    return hmac.new(key.encode(), PREFIX + session_id.encode(), hashlib.sha256).hexdigest()


def make(key: str, session_id: UUID) -> str:
    return f"{session_id}.{_mac(key, str(session_id))}"


def session_of(key: str, token: str) -> UUID | None:
    """The agent session a token was made for, or None when it was not made with this key. Never raises."""
    shape = SHAPE.fullmatch(token)
    if shape is None:
        return None
    left = shape.group(1)
    if not hmac.compare_digest(token[len(left) + 1 :], _mac(key, left)):
        return None
    return UUID(left)


def check_key_setting(settings: Settings) -> str:
    """The relay's key; the relay and the worker refuse to start without one long enough."""
    key = settings.relay_session_key
    if not key or len(key) < MIN_KEY:
        raise RuntimeError(f"RELAY_SESSION_KEY must be set, with at least {MIN_KEY} characters")
    return key


def looks_like(token: str, session_id: UUID) -> bool:
    """Whether a token has a relay token's shape and names this session; the MAC is not checked."""
    shape = SHAPE.fullmatch(token)
    return shape is not None and shape.group(1) == str(session_id)
