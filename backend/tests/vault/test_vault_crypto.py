"""The vault's envelope encryption: AES-256-GCM per value, its data key wrapped with HPKE to a hybrid ML-KEM-1024 + P-384
master key. No database."""

import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import mlkem

from app.vault.crypto import (
    ALGORITHM,
    BLOB_MARKER,
    MAX_VALUE_SIZE,
    PRIVATE_HALF_SIZE,
    PUBLIC_HALF_SIZE,
    ValueTooLarge,
    ValueUndecryptable,
    VaultError,
    VaultUnsupported,
    blob_key_id,
    fingerprint,
    generate_master_key,
    load_private_half,
    is_sealed_blob,
    load_public_half,
    open_blob,
    open_sealed,
    private_half_bytes,
    public_half_bytes,
    seal,
    seal_blob,
)

KAT = Path(__file__).resolve().parent.parent / "fixtures" / "vault_kat.json"
BLOB_KAT = Path(__file__).resolve().parent.parent / "fixtures" / "vault_blob_kat.json"


@pytest.fixture(scope="module")
def key():
    return generate_master_key()


def seal_with(key, secret_id, value):
    return seal(load_public_half(key.public_half()), secret_id, value)


def test_the_suite_builds_on_the_installed_library(key):
    assert len(public_half_bytes(key)) == PUBLIC_HALF_SIZE == 1665
    assert len(private_half_bytes(key)) == PRIVATE_HALF_SIZE == 112


def test_a_value_comes_back_the_same(key):
    secret_id = uuid4()
    wrapped_key, ciphertext = seal_with(key, secret_id, b"hunter2")
    assert open_sealed(key, secret_id, wrapped_key, ciphertext) == b"hunter2"


def test_two_seals_of_one_value_differ(key):
    secret_id = uuid4()
    first = seal_with(key, secret_id, b"hunter2")
    second = seal_with(key, secret_id, b"hunter2")
    assert first[0] != second[0]
    assert first[1] != second[1]


def test_a_wrapped_key_moved_to_another_secret_does_not_open(key):
    a, b = uuid4(), uuid4()
    wrapped_a, _ = seal_with(key, a, b"value of a")
    _, ciphertext_b = seal_with(key, b, b"value of b")
    with pytest.raises(ValueUndecryptable):
        open_sealed(key, b, wrapped_a, ciphertext_b)


def test_a_ciphertext_moved_to_another_secret_does_not_open(key):
    a, b = uuid4(), uuid4()
    _, ciphertext_a = seal_with(key, a, b"value of a")
    wrapped_b, _ = seal_with(key, b, b"value of b")
    with pytest.raises(ValueUndecryptable):
        open_sealed(key, b, wrapped_b, ciphertext_a)


@pytest.mark.parametrize("blob", ["wrapped_key", "ciphertext"])
@pytest.mark.parametrize("position", [0, -1])
def test_a_changed_byte_does_not_open(key, blob, position):
    secret_id = uuid4()
    blobs = dict(zip(("wrapped_key", "ciphertext"), seal_with(key, secret_id, b"hunter2")))
    changed = bytearray(blobs[blob])
    changed[position] ^= 0x01
    blobs[blob] = bytes(changed)
    with pytest.raises(ValueUndecryptable) as raised:
        open_sealed(key, secret_id, blobs["wrapped_key"], blobs["ciphertext"])
    assert str(raised.value) == "the value cannot be decrypted"
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


def test_another_master_key_does_not_open(key):
    secret_id = uuid4()
    wrapped_key, ciphertext = seal_with(key, secret_id, b"hunter2")
    with pytest.raises(ValueUndecryptable):
        open_sealed(generate_master_key(), secret_id, wrapped_key, ciphertext)


def test_a_short_ciphertext_does_not_open(key):
    secret_id = uuid4()
    wrapped_key, ciphertext = seal_with(key, secret_id, b"hunter2")
    with pytest.raises(ValueUndecryptable):
        open_sealed(key, secret_id, wrapped_key, ciphertext[:12])


@pytest.mark.parametrize("size", [1, MAX_VALUE_SIZE])
def test_value_sizes_that_fit(key, size):
    secret_id = uuid4()
    value = b"v" * size
    assert open_sealed(key, secret_id, *seal_with(key, secret_id, value)) == value


@pytest.mark.parametrize("size", [0, MAX_VALUE_SIZE + 1])
def test_value_sizes_that_do_not_fit(key, size):
    with pytest.raises(ValueTooLarge):
        seal_with(key, uuid4(), b"v" * size)


def test_the_halves_round_trip(key):
    secret_id = uuid4()
    sealed = seal_with(key, secret_id, b"hunter2")
    assert open_sealed(load_private_half(private_half_bytes(key)), secret_id, *sealed) == b"hunter2"

    sealed = seal(load_public_half(key.public_half()), secret_id, b"hunter3")
    assert open_sealed(key, secret_id, *sealed) == b"hunter3"
    assert public_half_bytes(load_private_half(private_half_bytes(key))) == key.public_half()

    with pytest.raises(ValueError):
        load_private_half(private_half_bytes(key)[:-1])
    with pytest.raises(ValueError):
        load_public_half(key.public_half() + b"\x00")


def test_fingerprint_is_sha256_of_the_public_half(key):
    public = key.public_half()
    assert fingerprint(public) == "sha256:" + hashlib.sha256(public).hexdigest()


def test_master_key_repr_holds_no_key(key):
    assert repr(key) == "MasterKey(***)"
    assert str(key) == "MasterKey(***)"


def test_the_errors_are_vault_errors():
    for error in (VaultUnsupported, ValueTooLarge, ValueUndecryptable):
        assert issubclass(error, VaultError)
    assert issubclass(VaultError, RuntimeError)


def test_the_known_answer_opens():
    kat = json.loads(KAT.read_text())
    assert kat["algorithm"] == ALGORITHM
    key = load_private_half(bytes.fromhex(kat["private_half"]))
    opened = open_sealed(
        key, UUID(kat["secret_id"]), bytes.fromhex(kat["wrapped_key"]), bytes.fromhex(kat["ciphertext"])
    )
    assert opened == bytes.fromhex(kat["value"]) == b"megooitadmin known answer"


def test_unsupported_ml_kem_is_one_clear_error(monkeypatch):
    def unsupported():
        raise UnsupportedAlgorithm("x")

    monkeypatch.setattr(mlkem.MLKEM1024PrivateKey, "generate", unsupported)
    with pytest.raises(VaultUnsupported, match="cryptography 50.0.2"):
        generate_master_key()


def seal_blob_with(key, vault_key_id, purpose, bound_to, value):
    return seal_blob(load_public_half(key.public_half()), vault_key_id, purpose, bound_to, value)


def test_a_sealed_blob_opens_to_the_same_value(key):
    row = str(uuid4())
    blob = seal_blob_with(key, uuid4(), "desktop-password", row, b"hunter2")
    assert open_blob(key, "desktop-password", row, blob) == b"hunter2"
    assert b"hunter2" not in blob


def test_another_purpose_does_not_open_it(key):
    row = str(uuid4())
    blob = seal_blob_with(key, uuid4(), "desktop-password", row, b"hunter2")
    with pytest.raises(ValueUndecryptable):
        open_blob(key, "channel-secret", row, blob)


def test_another_row_does_not_open_it(key):
    blob = seal_blob_with(key, uuid4(), "ssh-key", str(uuid4()), b"hunter2")
    with pytest.raises(ValueUndecryptable):
        open_blob(key, "ssh-key", str(uuid4()), blob)


def test_another_master_key_does_not_open_it(key):
    row = str(uuid4())
    blob = seal_blob_with(key, uuid4(), "recording-key", row, b"hunter2")
    with pytest.raises(ValueUndecryptable):
        open_blob(generate_master_key(), "recording-key", row, blob)


def test_a_changed_byte_does_not_open_it(key):
    row = str(uuid4())
    blob = seal_blob_with(key, uuid4(), "totp-secret", row, b"hunter2")
    for position in range(0, len(blob), 97):
        changed = bytearray(blob)
        changed[position] ^= 0x01
        with pytest.raises(ValueUndecryptable) as raised:
            open_blob(key, "totp-secret", row, bytes(changed))
        assert str(raised.value) == "the value cannot be decrypted"
        assert raised.value.__cause__ is None
    with pytest.raises(ValueUndecryptable):
        open_blob(key, "totp-secret", row, blob[:-1])


def test_the_marker_and_key_id_are_read(key):
    vault_key_id = uuid4()
    blob = seal_blob_with(key, vault_key_id, "email-password", "notification_email", b"hunter2")
    assert blob.startswith(BLOB_MARKER)
    assert len(BLOB_MARKER) == 8
    assert is_sealed_blob(blob)
    assert blob_key_id(blob) == vault_key_id


def test_an_old_blob_is_not_a_sealed_blob():
    old = os.urandom(12) + os.urandom(40)
    assert not is_sealed_blob(old)
    assert not is_sealed_blob(None)
    assert not is_sealed_blob(BLOB_MARKER + bytes(18))
    with pytest.raises(ValueUndecryptable):
        blob_key_id(old)


def test_an_unknown_purpose_or_empty_row_is_refused(key):
    with pytest.raises(ValueError):
        seal_blob_with(key, uuid4(), "api-token", str(uuid4()), b"hunter2")
    with pytest.raises(ValueError):
        seal_blob_with(key, uuid4(), "ssh-key", "", b"hunter2")


@pytest.mark.parametrize("size", [0, MAX_VALUE_SIZE + 1])
def test_an_empty_or_too_large_value_is_refused(key, size):
    with pytest.raises(ValueTooLarge):
        seal_blob_with(key, uuid4(), "ssh-key", str(uuid4()), b"v" * size)


def test_the_blob_known_answer_opens():
    kat = json.loads(BLOB_KAT.read_text())
    assert kat["purpose"] == "desktop-password"
    key = load_private_half(bytes.fromhex(kat["private_half"]))
    blob = bytes.fromhex(kat["blob"])
    assert blob_key_id(blob) == UUID(kat["vault_key_id"])
    opened = open_blob(key, kat["purpose"], str(UUID(kat["bound_to"])), blob)
    assert opened == bytes.fromhex(kat["value"]) == b"megooitadmin blob known answer"
