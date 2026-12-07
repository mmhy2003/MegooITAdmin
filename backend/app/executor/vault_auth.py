"""The vault door's tokens: each caller sends `Authorization: Bearer <its own token>`. The executor refuses to start
unless all three are set, long enough and different, and its messages name a variable, never a value."""

from itertools import combinations

from app.core.config import Settings
from app.executor.auth import MIN_TOKEN

CALLERS = ("backend", "collector", "logs")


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
