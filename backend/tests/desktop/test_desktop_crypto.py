from uuid import uuid4

import pytest

from app.core.config import get_settings
from app.desktop.crypto import PasswordUndecryptable, desktop_key, seal, unseal
from app.notify.crypto import notification_key
from app.remote.recording_crypto import master_key


@pytest.fixture
def clear_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_a_password_round_trips_and_every_seal_differs():
    account_id = uuid4()
    blob = seal("Correct horse 1!", account_id)
    assert b"Correct horse" not in blob
    assert unseal(blob, account_id) == "Correct horse 1!"
    assert seal("Correct horse 1!", account_id) != blob


def test_a_blob_moved_to_another_account_does_not_open():
    blob = seal("secret", uuid4())
    with pytest.raises(PasswordUndecryptable):
        unseal(blob, uuid4())


def test_the_key_is_its_own():
    key = desktop_key()
    assert len(key) == 32
    assert key != bytes.fromhex(get_settings().auth_secret_key)
    assert key != notification_key()
    assert key != master_key()


def test_a_truncated_or_altered_blob_does_not_open():
    account_id = uuid4()
    blob = seal("secret", account_id)
    with pytest.raises(PasswordUndecryptable):
        unseal(blob[:12], account_id)
    with pytest.raises(PasswordUndecryptable):
        unseal(blob[:-1], account_id)
    flipped = blob[:-1] + bytes([blob[-1] ^ 0x01])
    with pytest.raises(PasswordUndecryptable):
        unseal(flipped, account_id)


def test_a_changed_auth_secret_key_makes_old_passwords_unreadable(monkeypatch, clear_settings):
    account_id = uuid4()
    blob = seal("secret", account_id)
    monkeypatch.setenv("AUTH_SECRET_KEY", "ff" * 32)
    get_settings.cache_clear()
    with pytest.raises(PasswordUndecryptable):
        unseal(blob, account_id)
