"""The vault door's tokens: one per caller, each at least 32 characters and all five different. A bad one stops the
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


def test_five_good_tokens_pass():
    assert CALLERS == ("backend", "collector", "logs", "gateway", "agent")
    check_vault_tokens(_settings())


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("token", [None, ""])
def test_a_missing_token_stops_the_start(caller, token):
    name = f"VAULT_TOKEN_{caller.upper()}"
    with pytest.raises(RuntimeError, match=f"^{name} must be set, at least 32 characters$"):
        check_vault_tokens(_settings(**{caller: token}))


@pytest.mark.parametrize("caller", ["collector", "gateway", "agent"])
def test_a_short_token_stops_the_start(caller):
    short = "s" * 31
    name = f"VAULT_TOKEN_{caller.upper()}"
    with pytest.raises(RuntimeError, match=f"^{name} must be set, at least 32 characters$") as caught:
        check_vault_tokens(_settings(**{caller: short}))
    assert short not in str(caught.value)


@pytest.mark.parametrize(
    ("first", "second"), [("backend", "logs"), ("backend", "gateway"), ("logs", "gateway"), ("gateway", "agent")]
)
def test_two_equal_tokens_stop_the_start(first, second):
    same = "same-" + "x" * 32
    with pytest.raises(RuntimeError) as caught:
        check_vault_tokens(_settings(**{first: same, second: same}))
    assert str(caught.value) == f"VAULT_TOKEN_{first.upper()} and VAULT_TOKEN_{second.upper()} must be different"
    assert same not in str(caught.value)
