"""A relay token: an agent session's ID signed with the relay's own key."""

from uuid import UUID, uuid4

import pytest

from app.core.config import Settings
from app.gateway import tokens as gateway_tokens
from app.relay import tokens

KEY = "k" * 32
URL = "postgresql+asyncpg://x@y/z_test"


def _settings(key):
    return Settings(database_url=URL, relay_session_key=key)


def test_a_made_token_gives_its_session_back():
    session_id = uuid4()
    token = tokens.make(KEY, session_id)
    assert token.startswith(f"{session_id}.")
    assert tokens.session_of(KEY, token) == session_id


def _bad_tokens():
    session_id = uuid4()
    token = tokens.make(KEY, session_id)
    left, mac = token.split(".")
    return {
        "another_key": tokens.make("o" * 32, session_id),
        "the_mac_upper_cased": f"{left}.{mac.upper()}",
        "a_uuid_without_dashes": f"{UUID(left).hex}.{mac}",
        "extra_dots": f"{left}..{mac}",
        "empty": "",
        "a_63_character_mac": f"{left}.{mac[:63]}",
    }


BAD_TOKENS = _bad_tokens()


@pytest.mark.parametrize("case", list(BAD_TOKENS))
def test_a_bad_token_gives_no_session(case):
    assert tokens.session_of(KEY, BAD_TOKENS[case]) is None


def test_a_gateway_token_is_not_a_relay_token():
    session_id = uuid4()
    assert tokens.session_of(KEY, gateway_tokens.make(KEY, session_id)) is None
    assert gateway_tokens.session_of(KEY, tokens.make(KEY, session_id)) is None


@pytest.mark.parametrize("key", [None, "", "k" * 31])
def test_a_missing_or_short_key_is_refused_with_the_variables_name(key):
    with pytest.raises(RuntimeError, match="RELAY_SESSION_KEY must be set, with at least 32 characters"):
        tokens.check_key_setting(_settings(key))


def test_a_key_of_32_characters_is_returned():
    assert tokens.check_key_setting(_settings(KEY)) == KEY


def test_a_token_looks_like_its_own_session():
    session_id = uuid4()
    assert tokens.looks_like(tokens.make(KEY, session_id), session_id)


def _unlike_tokens():
    session_id = uuid4()
    return session_id, {
        "another_session": tokens.make(KEY, uuid4()),
        "a_non_hex_mac": f"{session_id}.{'g' * 64}",
        "garbage": "x",
    }


SESSION_ID, UNLIKE_TOKENS = _unlike_tokens()


@pytest.mark.parametrize("case", list(UNLIKE_TOKENS))
def test_a_token_of_another_shape_or_session_does_not_look_like_it(case):
    assert not tokens.looks_like(UNLIKE_TOKENS[case], SESSION_ID)
