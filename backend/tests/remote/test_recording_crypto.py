from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings
from app.remote.recording_crypto import (
    KEY_SIZE,
    NONCE_SIZE,
    RecordingUndecryptable,
    master_key,
    new_key,
    open_piece,
    seal_piece,
    unwrap_key,
    wrap_key,
)


def test_a_piece_round_trips_compressed():
    key, session_id = new_key(), uuid4()
    plain = b"a" * 100 * 1024
    blob = seal_piece(key, session_id, 0, plain)
    assert len(blob) < 2048
    assert open_piece(key, session_id, 0, blob) == plain


def test_a_piece_under_another_session_does_not_open():
    key = new_key()
    blob = seal_piece(key, uuid4(), 0, b"ls -la\r")
    with pytest.raises(RecordingUndecryptable):
        open_piece(key, uuid4(), 0, blob)


def test_a_piece_under_another_seq_does_not_open():
    key, session_id = new_key(), uuid4()
    blob = seal_piece(key, session_id, 3, b"ls -la\r")
    with pytest.raises(RecordingUndecryptable):
        open_piece(key, session_id, 4, blob)


def test_a_damaged_piece_does_not_open():
    key, session_id = new_key(), uuid4()
    blob = bytearray(seal_piece(key, session_id, 0, b"ls -la\r"))
    blob[NONCE_SIZE + 1] ^= 0x01
    with pytest.raises(RecordingUndecryptable):
        open_piece(key, session_id, 0, bytes(blob))
    with pytest.raises(RecordingUndecryptable):
        open_piece(key, session_id, 0, b"\x00" * NONCE_SIZE)
    with pytest.raises(RecordingUndecryptable):
        open_piece(new_key(), session_id, 0, seal_piece(key, session_id, 0, b"ls"))


def test_a_wrapped_key_unwraps_only_for_its_session():
    key, session_id = new_key(), uuid4()
    blob = wrap_key(key, session_id)
    assert key not in blob
    assert unwrap_key(blob, session_id) == key
    with pytest.raises(RecordingUndecryptable):
        unwrap_key(blob, uuid4())
    with pytest.raises(RecordingUndecryptable):
        unwrap_key(blob[:NONCE_SIZE], session_id)


def test_the_master_key_is_not_auth_secret_key_nor_the_notification_key():
    key = master_key()
    assert len(key) == 32
    assert key != get_settings().auth_key()
    info = b"megooitadmin notification secrets"
    assert key != HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(get_settings().auth_key())


def test_new_keys_differ():
    first, second = new_key(), new_key()
    assert len(first) == len(second) == KEY_SIZE == 32
    assert first != second
