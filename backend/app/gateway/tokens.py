"""Session tokens: what a caller sends with every tool call to prove which agent session it speaks for.

A token is the agent session's ID and an HMAC-SHA-256 of it made with GATEWAY_SESSION_KEY. A token
for anything but the agent's own turns also names its purpose: "platform" for the worker's own calls, "write_up" for a
write-up. The purpose decides the tools it opens. Nothing is stored: the gateway checks the MAC, then reads the agent
session's row.
"""

import hashlib
import hmac
import re
from typing import Literal, get_args
from uuid import UUID

from app.core.config import Settings

PREFIX = b"megooitadmin.gateway.session.v1:"
MIN_KEY = 32

Purpose = Literal["agent", "platform", "write_up"]
PURPOSES: tuple[Purpose, ...] = get_args(Purpose)

_MAC = re.compile(r"[0-9a-f]{64}")


def _mac(key: str, left: str) -> str:
    return hmac.new(key.encode(), PREFIX + left.encode(), hashlib.sha256).hexdigest()


def make(key: str, session_id: UUID, purpose: Purpose = "agent") -> str:
    """An agent's token is <session>.<mac>; any other names its purpose, which the MAC covers."""
    left = str(session_id) if purpose == "agent" else f"{session_id}.{purpose}"
    return f"{left}.{_mac(key, left)}"


def read(key: str, token: str) -> tuple[UUID, Purpose] | None:
    """The session and purpose a token was made for, or None when it was not made with this key. Never raises."""
    parts = token.split(".")
    if len(parts) not in (2, 3):
        return None
    name, mac = parts[0], parts[-1]
    purpose = "agent" if len(parts) == 2 else parts[1]
    if len(parts) == 3 and (purpose == "agent" or purpose not in PURPOSES):
        return None
    try:
        session_id = UUID(name)
    except ValueError:
        return None
    if str(session_id) != name or not _MAC.fullmatch(mac):
        return None
    left = name if len(parts) == 2 else f"{name}.{purpose}"
    return (session_id, purpose) if hmac.compare_digest(mac, _mac(key, left)) else None


def check_key_setting(settings: Settings) -> str:
    """The gateway's key; it refuses to start without one long enough."""
    key = settings.gateway_session_key
    if not key or len(key) < MIN_KEY:
        raise RuntimeError(f"GATEWAY_SESSION_KEY must be set, with at least {MIN_KEY} characters")
    return key
