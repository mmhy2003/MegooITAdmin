"""Old blobs, under a key derived from AUTH_SECRET_KEY, open only through app.vault.legacy: a desktop password as
app/desktop/crypto.py sealed it, a channel secret or the email password as app/notify/crypto.py sealed it, and a
recording's key as app/remote/recording_crypto.py wrapped it, and an authenticator secret as app/auth/crypto.py
encrypted it, before the vault held them."""

import os
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings
from app.vault.legacy import (
    LegacyUndecryptable,
    legacy_key,
    open_channel_secret,
    open_desktop_password,
    open_recording_key,
    open_totp_secret,
)

EMAIL_ROW = b"notification_email"


@pytest.fixture
def clear_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def desktop_key() -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"megooitadmin desktop passwords").derive(
        legacy_key()
    )


def notification_key() -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"megooitadmin notification secrets").derive(
        legacy_key()
    )


def old_channel_blob(plain: str, bound_to: bytes) -> bytes:
    """A channel secret (bound to the channel's ID) or the email password (bound to EMAIL_ROW) as the platform sealed
    it before the vault held it."""
    nonce = os.urandom(12)
    return nonce + AESGCM(notification_key()).encrypt(nonce, plain.encode(), bound_to)


def recordings_key() -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"megooitadmin session recordings").derive(
        legacy_key()
    )


def old_recording_key(key: bytes, session_id) -> bytes:
    """A recording's key as the platform wrapped it before the vault held it."""
    nonce = os.urandom(12)
    return nonce + AESGCM(recordings_key()).encrypt(nonce, key, b"recording-key:" + session_id.bytes)


def old_blob(password: str, account_id) -> bytes:
    """A desktop password as the platform sealed it before the vault held it."""
    nonce = os.urandom(12)
    return nonce + AESGCM(desktop_key()).encrypt(nonce, password.encode(), b"desktop-account:" + account_id.bytes)


def old_totp_blob(secret: str, user_id) -> bytes:
    """An authenticator secret as the platform encrypted it before the vault held it: under AUTH_SECRET_KEY itself."""
    nonce = os.urandom(12)
    return nonce + AESGCM(legacy_key()).encrypt(nonce, secret.encode(), user_id.bytes)


def test_the_legacy_key_is_auth_secret_key():
    assert legacy_key() == bytes.fromhex(get_settings().auth_secret_key)


def test_an_old_password_opens():
    account_id = uuid4()
    blob = old_blob("Correct horse 1!", account_id)
    assert b"Correct horse" not in blob
    assert open_desktop_password(blob, account_id) == "Correct horse 1!"


def test_a_blob_moved_to_another_account_does_not_open():
    blob = old_blob("secret", uuid4())
    with pytest.raises(LegacyUndecryptable):
        open_desktop_password(blob, uuid4())


def test_the_desktop_key_is_its_own():
    key = desktop_key()
    assert len(key) == 32
    assert key != legacy_key()
    assert key != notification_key()
    assert key != recordings_key()


def test_a_truncated_or_altered_blob_does_not_open():
    account_id = uuid4()
    blob = old_blob("secret", account_id)
    with pytest.raises(LegacyUndecryptable):
        open_desktop_password(blob[:12], account_id)
    with pytest.raises(LegacyUndecryptable):
        open_desktop_password(blob[:-1], account_id)
    flipped = blob[:-1] + bytes([blob[-1] ^ 0x01])
    with pytest.raises(LegacyUndecryptable):
        open_desktop_password(flipped, account_id)


def test_a_changed_auth_secret_key_makes_old_passwords_unreadable(monkeypatch, clear_settings):
    account_id = uuid4()
    blob = old_blob("secret", account_id)
    monkeypatch.setenv("AUTH_SECRET_KEY", "ff" * 32)
    get_settings.cache_clear()
    with pytest.raises(LegacyUndecryptable):
        open_desktop_password(blob, account_id)


def test_an_old_channel_secret_and_email_password_open():
    row = uuid4().bytes
    blob = old_channel_blob('{"url": "https://hooks.example.com/abc"}', row)
    assert b"hooks.example.com" not in blob
    assert open_channel_secret(blob, row) == '{"url": "https://hooks.example.com/abc"}'
    assert open_channel_secret(old_channel_blob("smtp-password", EMAIL_ROW), EMAIL_ROW) == "smtp-password"


def test_a_channel_blob_moved_to_another_row_does_not_open():
    blob = old_channel_blob("secret", uuid4().bytes)
    with pytest.raises(LegacyUndecryptable):
        open_channel_secret(blob, uuid4().bytes)
    with pytest.raises(LegacyUndecryptable):
        open_channel_secret(blob, EMAIL_ROW)


def test_the_notification_key_is_its_own():
    key = notification_key()
    assert len(key) == 32
    assert key != legacy_key()
    assert key != desktop_key()


def test_a_short_channel_blob_does_not_open():
    with pytest.raises(LegacyUndecryptable):
        open_channel_secret(b"\x00" * 12, EMAIL_ROW)


def test_an_old_recording_key_opens_only_for_its_session():
    key, session_id = os.urandom(32), uuid4()
    blob = old_recording_key(key, session_id)
    assert key not in blob
    assert open_recording_key(blob, session_id) == key
    with pytest.raises(LegacyUndecryptable):
        open_recording_key(blob, uuid4())
    with pytest.raises(LegacyUndecryptable):
        open_recording_key(blob[:12], session_id)


def test_the_recordings_key_is_its_own():
    key = recordings_key()
    assert len(key) == 32
    assert key != legacy_key()
    assert key != notification_key()


TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def test_an_old_authenticator_secret_opens_only_for_its_person():
    user_id = uuid4()
    blob = old_totp_blob(TOTP_SECRET, user_id)
    assert TOTP_SECRET.encode() not in blob
    assert open_totp_secret(blob, user_id) == TOTP_SECRET
    with pytest.raises(LegacyUndecryptable):
        open_totp_secret(blob, uuid4())


@pytest.mark.parametrize("length", [0, 12, 20])
def test_a_truncated_authenticator_blob_does_not_open(length):
    user_id = uuid4()
    with pytest.raises(LegacyUndecryptable):
        open_totp_secret(old_totp_blob(TOTP_SECRET, user_id)[:length], user_id)


def test_an_authenticator_blob_under_another_auth_secret_key_does_not_open(monkeypatch, clear_settings):
    user_id = uuid4()
    blob = old_totp_blob(TOTP_SECRET, user_id)
    monkeypatch.setenv("AUTH_SECRET_KEY", "ff" * 32)
    get_settings.cache_clear()
    with pytest.raises(LegacyUndecryptable):
        open_totp_secret(blob, user_id)
