"""Session tokens: what a caller sends with every tool call to prove which agent session it speaks for.

A token is the agent session's ID and an HMAC-SHA-256 of it made with GATEWAY_SESSION_KEY. Nothing is stored: the
gateway checks the MAC, then reads the agent session's row. The worker's task will import make().
"""

import hashlib
import hmac
import re
from uuid import UUID

from app.core.config import Settings

PREFIX = b"megooitadmin.gateway.session.v1:"
MIN_KEY = 32

_MAC = re.compile(r"[0-9a-f]{64}")


def _mac(key: str, session_id: str) -> str:
    return hmac.new(key.encode(), PREFIX + session_id.encode(), hashlib.sha256).hexdigest()


def make(key: str, session_id: UUID) -> str:
    return f"{session_id}.{_mac(key, str(session_id))}"


def session_of(key: str, token: str) -> UUID | None:
    """The agent session a token was made for, or None when it was not made with this key. Never raises."""
    parts = token.split(".")
    if len(parts) != 2:
        return None
    left, mac = parts
    try:
        session_id = UUID(left)
    except ValueError:
        return None
    if str(session_id) != left or not _MAC.fullmatch(mac):
        return None
    if not hmac.compare_digest(mac, _mac(key, left)):
        return None
    return session_id


def check_key_setting(settings: Settings) -> str:
    """The gateway's key; it refuses to start without one long enough."""
    key = settings.gateway_session_key
    if not key or len(key) < MIN_KEY:
        raise RuntimeError(f"GATEWAY_SESSION_KEY must be set, with at least {MIN_KEY} characters")
    return key
