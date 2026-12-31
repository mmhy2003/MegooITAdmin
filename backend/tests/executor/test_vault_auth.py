"""The vault door's tokens: one per caller, each at least 32 characters and all different. The relay's may be unset.
A bad one stops the executor's start with a message that names the variable, never a value."""

import pytest
from vault_door_helpers import vault_client, vault_settings

from app.core.config import Settings
from app.executor.vault_auth import CALLERS, OPTIONAL_CALLERS, check_vault_tokens
from app.executor.vault_door import create_vault_app
from app.vault.crypto import generate_master_key

URL = "postgresql+asyncpg://user:secret@localhost:5432/example_test"
TOKENS = {caller: f"{caller}-" + "t" * 32 for caller in CALLERS}


def _settings(**tokens: str | None) -> Settings:
    values = {f"vault_token_{caller}": TOKENS[caller] for caller in CALLERS}
    values.update({f"vault_token_{caller}": token for caller, token in tokens.items()})
    return Settings(database_url=URL, **values)


def test_six_good_tokens_pass():
    assert CALLERS == ("backend", "collector", "logs", "gateway", "agent", "indexer")
    check_vault_tokens(_settings())


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("token", [None, ""])
def test_a_missing_token_stops_the_start(caller, token):
    name = f"VAULT_TOKEN_{caller.upper()}"
    with pytest.raises(RuntimeError, match=f"^{name} must be set, at least 32 characters$"):
        check_vault_tokens(_settings(**{caller: token}))


@pytest.mark.parametrize("caller", ["collector", "gateway", "agent", "indexer"])
def test_a_short_token_stops_the_start(caller):
    short = "s" * 31
    name = f"VAULT_TOKEN_{caller.upper()}"
    with pytest.raises(RuntimeError, match=f"^{name} must be set, at least 32 characters$") as caught:
        check_vault_tokens(_settings(**{caller: short}))
    assert short not in str(caught.value)


@pytest.mark.parametrize(
    ("first", "second"),
    [("backend", "logs"), ("backend", "gateway"), ("logs", "gateway"), ("gateway", "agent"), ("agent", "indexer")],
)
def test_two_equal_tokens_stop_the_start(first, second):
    same = "same-" + "x" * 32
    with pytest.raises(RuntimeError) as caught:
        check_vault_tokens(_settings(**{first: same, second: same}))
    assert str(caught.value) == f"VAULT_TOKEN_{first.upper()} and VAULT_TOKEN_{second.upper()} must be different"
    assert same not in str(caught.value)


@pytest.mark.parametrize("token", [None, ""])
def test_an_unset_relay_token_passes(token):
    assert OPTIONAL_CALLERS == ("relay",)
    check_vault_tokens(_settings(relay=token))


def test_a_short_relay_token_stops_the_start():
    short = "s" * 31
    with pytest.raises(RuntimeError) as caught:
        check_vault_tokens(_settings(relay=short))
    assert str(caught.value) == "VAULT_TOKEN_RELAY must be at least 32 characters, or unset"
    assert short not in str(caught.value)


@pytest.mark.parametrize("caller", CALLERS)
def test_a_relay_token_equal_to_another_callers_stops_the_start(caller):
    with pytest.raises(RuntimeError) as caught:
        check_vault_tokens(_settings(relay=TOKENS[caller]))
    assert str(caught.value) == f"VAULT_TOKEN_{caller.upper()} and VAULT_TOKEN_RELAY must be different"
    assert TOKENS[caller] not in str(caught.value)


async def test_bearer_none_is_refused_when_the_relay_token_is_unset(executor_sessions):
    settings = vault_settings().model_copy(update={"vault_token_relay": None})
    app = create_vault_app(settings, sessions=executor_sessions, private_half=generate_master_key())
    async with vault_client(app, "None") as client:
        response = await client.post("/internal/openings/ssh-key")

    assert (response.status_code, response.json()) == (401, {"detail": "invalid_token"})
