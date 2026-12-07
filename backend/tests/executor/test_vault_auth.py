"""The vault door's tokens: one per caller, each at least 32 characters and all three different. A bad one stops the
executor's start with a message that names the variable, never a value."""

import pytest

from app.core.config import Settings
from app.executor.vault_auth import CALLERS, check_vault_tokens

URL = "postgresql+asyncpg://user:secret@localhost:5432/example_test"
TOKENS = {caller: f"{caller}-" + "t" * 32 for caller in CALLERS}


def _settings(**tokens: str | None) -> Settings:
    values = {f"vault_token_{caller}": TOKENS[caller] for caller in CALLERS}
    values.update({f"vault_token_{caller}": token for caller, token in tokens.items()})
    return Settings(database_url=URL, **values)


def test_three_good_tokens_pass():
    assert CALLERS == ("backend", "collector", "logs")
    check_vault_tokens(_settings())


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("token", [None, ""])
def test_a_missing_token_stops_the_start(caller, token):
    name = f"VAULT_TOKEN_{caller.upper()}"
    with pytest.raises(RuntimeError, match=f"^{name} must be set, at least 32 characters$"):
        check_vault_tokens(_settings(**{caller: token}))


def test_a_short_token_stops_the_start():
    short = "s" * 31
    with pytest.raises(RuntimeError, match="^VAULT_TOKEN_COLLECTOR must be set, at least 32 characters$") as caught:
        check_vault_tokens(_settings(collector=short))
    assert short not in str(caught.value)


def test_two_equal_tokens_stop_the_start():
    same = "same-" + "x" * 32
    with pytest.raises(RuntimeError) as caught:
        check_vault_tokens(_settings(backend=same, logs=same))
    assert str(caught.value) == "VAULT_TOKEN_BACKEND and VAULT_TOKEN_LOGS must be different"
    assert same not in str(caught.value)
