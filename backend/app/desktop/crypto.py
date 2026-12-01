"""Desktop account passwords encrypted with AES-256-GCM, under a key of their own.

The passwords are write-only: the platform reads one only to hand it to guacd, and nobody sees it again. They stay
here until the vault (Phase 3) holds them. The key is derived from AUTH_SECRET_KEY with HKDF, so it is neither the key
of the authenticator secrets, nor the notification key, nor the recordings' master key; a changed AUTH_SECRET_KEY
makes every stored password unreadable, and each account must be given its password again.

A blob is a 12-byte random nonce followed by the ciphertext and its tag. Its associated data is b"desktop-account:"
and the account's ID, so a blob copied to another account does not decrypt.
"""

import os
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

NONCE_SIZE = 12
_INFO = b"megooitadmin desktop passwords"
_AAD = b"desktop-account:"


class PasswordUndecryptable(Exception):
    pass


def desktop_key() -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(get_settings().auth_key())


def seal(password: str, account_id: UUID) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    return nonce + AESGCM(desktop_key()).encrypt(nonce, password.encode(), _AAD + account_id.bytes)


def unseal(blob: bytes, account_id: UUID) -> str:
    if len(blob) <= NONCE_SIZE:
        raise PasswordUndecryptable
    try:
        plain = AESGCM(desktop_key()).decrypt(blob[:NONCE_SIZE], blob[NONCE_SIZE:], _AAD + account_id.bytes)
    except InvalidTag:
        raise PasswordUndecryptable from None
    return plain.decode()
