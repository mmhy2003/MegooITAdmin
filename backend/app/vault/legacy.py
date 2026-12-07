"""Old blobs: values encrypted under a key derived from AUTH_SECRET_KEY, before the vault held them. Only the re-seal
opens them, once, to seal each again; this module is the only place that reads AUTH_SECRET_KEY's key.

A desktop password's old blob is a 12-byte random nonce followed by the AES-256-GCM ciphertext and its tag, under an
HKDF key of its own, with b"desktop-account:" and the account's ID as associated data."""

from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

NONCE_SIZE = 12
_DESKTOP_INFO = b"megooitadmin desktop passwords"
_DESKTOP_AAD = b"desktop-account:"


class LegacyUndecryptable(Exception):
    """The old blob does not open: altered, of another row, or under another AUTH_SECRET_KEY."""


def legacy_key() -> bytes:
    """AUTH_SECRET_KEY's 32 bytes, from which each old blob's key was derived."""
    return get_settings().auth_key()


def _derive(info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(legacy_key())


def open_desktop_password(blob: bytes, account_id: UUID) -> str:
    if len(blob) <= NONCE_SIZE:
        raise LegacyUndecryptable
    try:
        plain = AESGCM(_derive(_DESKTOP_INFO)).decrypt(
            blob[:NONCE_SIZE], blob[NONCE_SIZE:], _DESKTOP_AAD + account_id.bytes
        )
    except InvalidTag:
        raise LegacyUndecryptable from None
    return plain.decode()
