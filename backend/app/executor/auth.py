"""The door's token. A caller sends `Authorization: Bearer <EXECUTOR_TOKEN>`; with no token set the door stays shut.
A wrong or missing token is recorded as executor.access_denied, never with what was sent."""

import hmac
import logging

from fastapi import HTTPException, Request

from app.audit import record, source_of
from app.core.config import Settings
from app.executor import audit

logger = logging.getLogger("app.executor")

MIN_TOKEN = 32


def check_token_setting(settings: Settings) -> None:
    """A set token must be long enough. Unset or empty is allowed: the door then refuses every request."""
    token = settings.executor_token
    if token and len(token) < MIN_TOKEN:
        raise RuntimeError(f"EXECUTOR_TOKEN must be at least {MIN_TOKEN} characters, or unset to keep the door shut")


async def require_token(request: Request) -> None:
    """A route dependency: 503 while no token is set, 401 with an access_denied event for any other header."""
    token = request.app.state.settings.executor_token
    if not token:
        logger.warning("a request reached the door, but EXECUTOR_TOKEN is not set: the door is shut")
        raise HTTPException(503, "no_caller_configured")
    sent = request.headers.get("authorization", "")
    if hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
        return
    async with request.app.state.sessions() as session:
        # record() last: it holds the audit chain lock until the commit.
        await record(session, audit.access_denied(source_of(request)))
        await session.commit()
    raise HTTPException(401, "invalid_token")
