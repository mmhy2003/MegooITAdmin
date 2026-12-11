"""The vault door's tokens: each caller sends `Authorization: Bearer <its own token>`, and the token tells the executor
which caller asks. The executor refuses to start unless all five are set, long enough and different, and its messages
name a variable, never a value."""

import hmac
import logging
from itertools import combinations

from fastapi import HTTPException, Request

from app.audit import record, source_of
from app.core.config import Settings
from app.executor import audit
from app.executor.auth import MIN_TOKEN

logger = logging.getLogger("app.executor.vault")

CALLERS = ("backend", "collector", "logs", "gateway", "agent")


def _variable(caller: str) -> str:
    return f"VAULT_TOKEN_{caller.upper()}"


def check_vault_tokens(settings: Settings) -> None:
    tokens = {caller: getattr(settings, f"vault_token_{caller}") for caller in CALLERS}
    for caller, token in tokens.items():
        if not token or len(token) < MIN_TOKEN:
            raise RuntimeError(f"{_variable(caller)} must be set, at least {MIN_TOKEN} characters")
    for first, second in combinations(CALLERS, 2):
        if tokens[first] == tokens[second]:
            raise RuntimeError(f"{_variable(first)} and {_variable(second)} must be different")


async def caller_of(request: Request) -> str:
    """A route dependency: the caller whose token was sent. The header is compared with all five tokens, always all
    five. No match is 401 with a vault.access_denied event that holds neither a caller nor what was sent."""
    settings = request.app.state.settings
    sent = request.headers.get("authorization", "").encode()
    matches = [
        hmac.compare_digest(sent, f"Bearer {getattr(settings, f'vault_token_{caller}')}".encode()) for caller in CALLERS
    ]
    if any(matches):
        return CALLERS[matches.index(True)]
    logger.warning("vault door: a request with a wrong or missing token was refused")
    async with request.app.state.sessions() as session:
        # record() last: it holds the audit chain lock until the commit.
        await record(session, audit.vault_access_denied(source_of(request)))
        await session.commit()
    raise HTTPException(401, "invalid_token")
