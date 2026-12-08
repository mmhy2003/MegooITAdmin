"""Old blobs: values encrypted under a key derived from AUTH_SECRET_KEY, before the vault held them. Only the re-seal
opens them, once, to seal each again; this module is the only place that reads AUTH_SECRET_KEY's key.

Each old blob is a 12-byte random nonce followed by the AES-256-GCM ciphertext and its tag, under an HKDF key of its
kind. A desktop password's associated data is b"desktop-account:" and the account's ID. A channel secret's is the
channel's ID, and the email password's is b"notification_email". A recording's key's is b"recording-key:" and the
session's ID. An authenticator secret is under AUTH_SECRET_KEY's 32 bytes themselves, and its associated data is the
person's ID."""

from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

NONCE_SIZE = 12
_DESKTOP_INFO = b"megooitadmin desktop passwords"
_DESKTOP_AAD = b"desktop-account:"
_NOTIFICATION_INFO = b"megooitadmin notification secrets"
_RECORDING_INFO = b"megooitadmin session recordings"
_RECORDING_AAD = b"recording-key:"


class LegacyUndecryptable(Exception):
    """The old blob does not open: altered, of another row, or under another AUTH_SECRET_KEY."""


def legacy_key() -> bytes:
    """AUTH_SECRET_KEY's 32 bytes, from which each old blob's key was derived."""
    return get_settings().auth_key()


def _derive(info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(legacy_key())


def _open_with(key: bytes, blob: bytes, associated: bytes) -> bytes:
    if len(blob) <= NONCE_SIZE:
        raise LegacyUndecryptable
    try:
        return AESGCM(key).decrypt(blob[:NONCE_SIZE], blob[NONCE_SIZE:], associated)
    except InvalidTag:
        raise LegacyUndecryptable from None


def _open(info: bytes, blob: bytes, associated: bytes) -> bytes:
    return _open_with(_derive(info), blob, associated)


def open_desktop_password(blob: bytes, account_id: UUID) -> str:
    return _open(_DESKTOP_INFO, blob, _DESKTOP_AAD + account_id.bytes).decode()


def open_channel_secret(blob: bytes, bound_to: bytes) -> str:
    """A channel's secret parts (bound_to is the channel's ID bytes) or the email password (b"notification_email")."""
    return _open(_NOTIFICATION_INFO, blob, bound_to).decode()


def open_recording_key(blob: bytes, session_id: UUID) -> bytes:
    """A recording's raw key, as app/remote/recording_crypto.py wrapped it."""
    return _open(_RECORDING_INFO, blob, _RECORDING_AAD + session_id.bytes)


def open_totp_secret(blob: bytes, user_id: UUID) -> str:
    """An authenticator secret (active or pending), as app/auth/crypto.py encrypted it."""
    return _open_with(legacy_key(), blob, user_id.bytes).decode()
