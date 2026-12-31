"""The vault door's tokens: each caller sends `Authorization: Bearer <its own token>`, and the token tells the executor
which caller asks. The executor refuses to start unless the six required ones are set, the relay's is unset or long
enough, and all are different. Its messages name a variable, never a value."""

import hmac
import logging
from itertools import combinations

from fastapi import HTTPException, Request

from app.audit import record, source_of
from app.core.config import Settings
from app.executor import audit
from app.executor.auth import MIN_TOKEN

logger = logging.getLogger("app.executor.vault")

CALLERS = ("backend", "collector", "logs", "gateway", "agent", "indexer")
# Callers whose token may be unset: then the door knows no such caller.
OPTIONAL_CALLERS = ("relay",)


def _variable(caller: str) -> str:
    return f"VAULT_TOKEN_{caller.upper()}"


def _tokens(settings: Settings) -> dict[str, str]:
    """The tokens the door knows: the six required ones, and each optional one that is set and not empty."""
    tokens = {caller: getattr(settings, f"vault_token_{caller}") for caller in CALLERS}
    for caller in OPTIONAL_CALLERS:
        if token := getattr(settings, f"vault_token_{caller}"):
            tokens[caller] = token
    return tokens


def check_vault_tokens(settings: Settings) -> None:
    for caller in CALLERS:
        token = getattr(settings, f"vault_token_{caller}")
        if not token or len(token) < MIN_TOKEN:
            raise RuntimeError(f"{_variable(caller)} must be set, at least {MIN_TOKEN} characters")
    tokens = _tokens(settings)
    for caller in OPTIONAL_CALLERS:
        if caller in tokens and len(tokens[caller]) < MIN_TOKEN:
            raise RuntimeError(f"{_variable(caller)} must be at least {MIN_TOKEN} characters, or unset")
    for first, second in combinations(tokens, 2):
        if tokens[first] == tokens[second]:
            raise RuntimeError(f"{_variable(first)} and {_variable(second)} must be different")


async def caller_of(request: Request) -> str:
    """A route dependency: the caller whose token was sent. The header is compared with every token the door knows,
    always all of them; an unset optional token is not one, so it never matches. No match is 401 with a
    vault.access_denied event that holds neither a caller nor what was sent."""
    tokens = _tokens(request.app.state.settings)
    sent = request.headers.get("authorization", "").encode()
    matches = [hmac.compare_digest(sent, f"Bearer {token}".encode()) for token in tokens.values()]
    if any(matches):
        return list(tokens)[matches.index(True)]
    logger.warning("vault door: a request with a wrong or missing token was refused")
    async with request.app.state.sessions() as session:
        # record() last: it holds the audit chain lock until the commit.
        await record(session, audit.vault_access_denied(source_of(request)))
        await session.commit()
    raise HTTPException(401, "invalid_token")
