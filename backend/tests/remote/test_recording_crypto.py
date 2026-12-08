from uuid import uuid4

import pytest

from app.remote import recording_crypto
from app.remote.recording_crypto import KEY_SIZE, NONCE_SIZE, RecordingUndecryptable, new_key, open_piece, seal_piece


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


def test_no_key_of_its_own_wraps_a_recording_key():
    """Each recording's key is sealed to the vault (app.vault.sealing): this module no longer derives a master key."""
    assert not hasattr(recording_crypto, "master_key")
    assert not hasattr(recording_crypto, "wrap_key")
    assert not hasattr(recording_crypto, "unwrap_key")


def test_new_keys_differ():
    first, second = new_key(), new_key()
    assert len(first) == len(second) == KEY_SIZE == 32
    assert first != second
