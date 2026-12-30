"""A session token: an agent session's ID, and its purpose when it is not the agent's, signed with the gateway's key."""

import hashlib
import hmac
from uuid import UUID, uuid4

import pytest

from app.core.config import Settings
from app.gateway import tokens

KEY = "k" * 32
URL = "postgresql+asyncpg://x@y/z_test"


def _settings(key):
    return Settings(database_url=URL, gateway_session_key=key)


@pytest.mark.parametrize("purpose", tokens.PURPOSES)
def test_a_made_token_gives_its_session_and_purpose_back(purpose):
    session_id = uuid4()
    token = tokens.make(KEY, session_id, purpose)
    assert token.startswith(f"{session_id}.")
    assert tokens.read(KEY, token) == (session_id, purpose)


def test_an_agents_token_keeps_the_form_it_had_before_purposes():
    session_id = uuid4()
    mac = hmac.new(KEY.encode(), b"megooitadmin.gateway.session.v1:" + str(session_id).encode(), hashlib.sha256)
    assert tokens.make(KEY, session_id) == tokens.make(KEY, session_id, "agent") == f"{session_id}.{mac.hexdigest()}"


def test_a_purpose_cannot_be_changed():
    token = tokens.make(KEY, uuid4(), "platform")
    session_id, _, mac = token.split(".")
    assert tokens.read(KEY, token.replace("platform", "write_up")) is None
    assert tokens.read(KEY, f"{session_id}.{mac}") is None


def _signed(left: str) -> str:
    return f"{left}.{hmac.new(KEY.encode(), tokens.PREFIX + left.encode(), hashlib.sha256).hexdigest()}"


@pytest.mark.parametrize("purpose", ["agent", "admin", ""])
def test_a_named_purpose_that_no_token_has_is_refused_though_signed(purpose):
    assert tokens.read(KEY, _signed(f"{uuid4()}.{purpose}")) is None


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
    assert tokens.read(KEY, BAD_TOKENS[case]) is None


@pytest.mark.parametrize("key", [None, "", "k" * 31])
def test_a_missing_or_short_key_is_refused_with_the_variables_name(key):
    with pytest.raises(RuntimeError, match="GATEWAY_SESSION_KEY must be set, with at least 32 characters"):
        tokens.check_key_setting(_settings(key))


def test_a_key_of_32_characters_is_returned():
    assert tokens.check_key_setting(_settings(KEY)) == KEY
