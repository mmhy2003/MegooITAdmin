"""Session recordings encrypted with AES-256-GCM, under a key of their own.

Each recording has a random 32-byte key. It is stored sealed to the vault (app.vault.sealing, purpose recording-key,
bound to the session's ID), so only the executor opens it, and a key copied to another session does not open.

A piece of a recording is compressed with zlib, then sealed under the recording's key. Its associated data is the
session's ID and the piece's sequence number (4 bytes, big-endian), so a piece moved to another session or another
place in the same recording does not open. Every blob is a 12-byte random nonce followed by the ciphertext and tag.
"""

import os
import zlib
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_SIZE = 12
KEY_SIZE = 32


class RecordingUndecryptable(Exception):
    pass


def new_key() -> bytes:
    return os.urandom(KEY_SIZE)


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
