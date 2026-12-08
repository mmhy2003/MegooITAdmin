"""A session token: an agent session's ID signed with the gateway's key."""

from uuid import UUID, uuid4

import pytest

from app.core.config import Settings
from app.gateway import tokens

KEY = "k" * 32
URL = "postgresql+asyncpg://x@y/z_test"


def _settings(key):
    return Settings(database_url=URL, gateway_session_key=key)


def test_a_made_token_gives_its_session_back():
    session_id = uuid4()
    token = tokens.make(KEY, session_id)
    assert token.startswith(f"{session_id}.")
    assert tokens.session_of(KEY, token) == session_id


def _bad_tokens():
    session_id = uuid4()
    token = tokens.make(KEY, session_id)
    left, mac = token.split(".")
    changed = "0" if mac[0] != "0" else "1"
    return {
        "another_id_with_the_mac_kept": f"{uuid4()}.{mac}",
        "one_mac_character_changed": f"{left}.{changed}{mac[1:]}",
        "another_key": tokens.make("o" * 32, session_id),
        "the_mac_upper_cased": f"{left}.{mac.upper()}",
        "an_extra_dot": f"{token}.",
        "a_uuid_without_dashes": f"{UUID(left).hex}.{mac}",
        "empty": "",
        "garbage": "garbage",
    }


BAD_TOKENS = _bad_tokens()


@pytest.mark.parametrize("case", list(BAD_TOKENS))
def test_a_bad_token_gives_no_session(case):
    assert tokens.session_of(KEY, BAD_TOKENS[case]) is None


@pytest.mark.parametrize("key", [None, "", "k" * 31])
def test_a_missing_or_short_key_is_refused_with_the_variables_name(key):
    with pytest.raises(RuntimeError, match="GATEWAY_SESSION_KEY must be set, with at least 32 characters"):
        tokens.check_key_setting(_settings(key))


def test_a_key_of_32_characters_is_returned():
    assert tokens.check_key_setting(_settings(KEY)) == KEY
