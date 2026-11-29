"""Session recordings encrypted with AES-256-GCM, under a key of their own.

Each recording has a random 32-byte key. It is stored wrapped: sealed with a master key derived from AUTH_SECRET_KEY
with HKDF, so the master key is neither the key of the authenticator secrets nor the notification key. The wrapped
key's associated data is b"recording-key:" and the session's ID, so a key copied to another session does not unwrap.

A piece of a recording is compressed with zlib, then sealed under the recording's key. Its associated data is the
session's ID and the piece's sequence number (4 bytes, big-endian), so a piece moved to another session or another
place in the same recording does not open. Every blob is a 12-byte random nonce followed by the ciphertext and tag.
"""

import os
import zlib
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

NONCE_SIZE = 12
KEY_SIZE = 32
_INFO = b"megooitadmin session recordings"
_KEY_AAD = b"recording-key:"


class RecordingUndecryptable(Exception):
    pass


def master_key() -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(get_settings().auth_key())


def new_key() -> bytes:
    return os.urandom(KEY_SIZE)


def wrap_key(key: bytes, session_id: UUID) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    return nonce + AESGCM(master_key()).encrypt(nonce, key, _KEY_AAD + session_id.bytes)


def unwrap_key(blob: bytes, session_id: UUID) -> bytes:
    if len(blob) <= NONCE_SIZE:
        raise RecordingUndecryptable
    try:
        return AESGCM(master_key()).decrypt(blob[:NONCE_SIZE], blob[NONCE_SIZE:], _KEY_AAD + session_id.bytes)
    except InvalidTag:
        raise RecordingUndecryptable from None


def _piece_aad(session_id: UUID, seq: int) -> bytes:
    return session_id.bytes + seq.to_bytes(4, "big")


def seal_piece(key: bytes, session_id: UUID, seq: int, plain: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    return nonce + AESGCM(key).encrypt(nonce, zlib.compress(plain, 6), _piece_aad(session_id, seq))


def open_piece(key: bytes, session_id: UUID, seq: int, blob: bytes) -> bytes:
    if len(blob) <= NONCE_SIZE:
        raise RecordingUndecryptable
    try:
        return zlib.decompress(AESGCM(key).decrypt(blob[:NONCE_SIZE], blob[NONCE_SIZE:], _piece_aad(session_id, seq)))
    except (InvalidTag, zlib.error):
        raise RecordingUndecryptable from None
