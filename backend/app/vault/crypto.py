"""Envelope encryption for the vault. Each value is AES-256-GCM under a data key of its own, and the data key is wrapped
with HPKE to a hybrid ML-KEM-1024 + P-384 master key: a quantum computer has to break ML-KEM and a classical attacker
has to break P-384. Anyone with the public half can seal a value; only the private half opens one. The secret's ID is
bound into both layers, so a blob moved to another secret does not open. No I/O here: the key file and the database
live elsewhere."""

import hashlib
import os
from dataclasses import dataclass
from functools import cache
from uuid import UUID

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hpke, serialization
from cryptography.hazmat.primitives.asymmetric import ec, mlkem
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ALGORITHM = "hpke-mlkem1024-p384-hkdf-sha512-aes256gcm"
NONCE_SIZE = 12
DATA_KEY_SIZE = 32
MAX_VALUE_SIZE = 64 * 1024
MLKEM_SEED_SIZE = 64  # MLKEM1024PrivateKey.private_bytes_raw()
P384_SCALAR_SIZE = 48
PRIVATE_HALF_SIZE = 112  # seed || P-384 scalar (big-endian)
MLKEM_PUBLIC_SIZE = 1568
P384_POINT_SIZE = 97  # X9.62 uncompressed point
PUBLIC_HALF_SIZE = 1665  # ML-KEM-1024 public key || P-384 point
_VALUE_AD = b"secret-value:"
_WRAP_INFO = b"megooitadmin vault data key:"
_UNSUPPORTED = "the installed cryptography has no ML-KEM-1024: install cryptography 50.0.2 or newer from its PyPI wheels"
_UNDECRYPTABLE = "the value cannot be decrypted"
# A sealed blob: one vault-held value in one column, bound to its purpose and its row.
BLOB_MARKER = b"MGVAULT\x01"
PURPOSES = frozenset(
    {
        "ssh-key",
        "desktop-password",
        "channel-secret",
        "email-password",
        "recording-key",
        "totp-secret",
        "model-key",
        "embedding-key",
        "agent-key",
        "audit-export-key",
    }
)
_BLOB_INFO = b"megooitadmin vault "
_KEY_ID_SIZE = 16
_LENGTH_SIZE = 2  # the wrapped key's length, big-endian
_BLOB_HEADER_SIZE = len(BLOB_MARKER) + _KEY_ID_SIZE + _LENGTH_SIZE


class VaultError(RuntimeError):
    pass


class VaultUnsupported(VaultError):
    """ML-KEM-1024 is missing in the installed cryptography."""


class ValueTooLarge(VaultError):
    """A value is empty or larger than MAX_VALUE_SIZE."""


class ValueUndecryptable(VaultError):
    """Any failure to open a value. It never says which layer failed."""


@dataclass(frozen=True, repr=False)
class MasterKey:
    mlkem: mlkem.MLKEM1024PrivateKey
    p384: ec.EllipticCurvePrivateKey

    def __repr__(self) -> str:
        return "MasterKey(***)"

    def private_half(self) -> hpke.MLKEM1024P384PrivateKey:
        return hpke.MLKEM1024P384PrivateKey(self.mlkem, self.p384)

    def public_half(self) -> bytes:
        return public_half_bytes(self)


@cache
def _suite() -> hpke.Suite:
    try:
        return hpke.Suite(hpke.KEM.MLKEM1024_P384, hpke.KDF.HKDF_SHA512, hpke.AEAD.AES_256_GCM)
    except UnsupportedAlgorithm:
        raise VaultUnsupported(_UNSUPPORTED) from None


def generate_master_key() -> MasterKey:
    try:
        return MasterKey(mlkem.MLKEM1024PrivateKey.generate(), ec.generate_private_key(ec.SECP384R1()))
    except UnsupportedAlgorithm:
        raise VaultUnsupported(_UNSUPPORTED) from None


def private_half_bytes(key: MasterKey) -> bytes:
    scalar = key.p384.private_numbers().private_value.to_bytes(P384_SCALAR_SIZE, "big")
    return key.mlkem.private_bytes_raw() + scalar


def load_private_half(data: bytes) -> MasterKey:
    if len(data) != PRIVATE_HALF_SIZE:
        raise ValueError("the master key file is damaged")
    seed, scalar = data[:MLKEM_SEED_SIZE], data[MLKEM_SEED_SIZE:]
    try:
        mlkem_key = mlkem.MLKEM1024PrivateKey.from_seed_bytes(seed)
    except UnsupportedAlgorithm:
        raise VaultUnsupported(_UNSUPPORTED) from None
    return MasterKey(mlkem_key, ec.derive_private_key(int.from_bytes(scalar, "big"), ec.SECP384R1()))


def public_half_bytes(key: MasterKey) -> bytes:
    mlkem_public = key.mlkem.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    point = key.p384.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return mlkem_public + point


def load_public_half(data: bytes) -> hpke.MLKEM1024P384PublicKey:
    if len(data) != PUBLIC_HALF_SIZE:
        raise ValueError(f"a public half is {PUBLIC_HALF_SIZE} bytes")
    try:
        mlkem_public = mlkem.MLKEM1024PublicKey.from_public_bytes(data[:MLKEM_PUBLIC_SIZE])
    except UnsupportedAlgorithm:
        raise VaultUnsupported(_UNSUPPORTED) from None
    point = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP384R1(), data[MLKEM_PUBLIC_SIZE:])
    return hpke.MLKEM1024P384PublicKey(mlkem_public, point)


def fingerprint(public_half: bytes) -> str:
    return "sha256:" + hashlib.sha256(public_half).hexdigest()


def seal(public_half: hpke.MLKEM1024P384PublicKey, secret_id: UUID, value: bytes) -> tuple[bytes, bytes]:
    """Return (wrapped_key, ciphertext) for one value of one secret."""
    if not 1 <= len(value) <= MAX_VALUE_SIZE:
        raise ValueTooLarge(f"a value is 1 byte to {MAX_VALUE_SIZE} bytes")
    data_key = os.urandom(DATA_KEY_SIZE)
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = nonce + AESGCM(data_key).encrypt(nonce, value, _VALUE_AD + secret_id.bytes)
    wrapped_key = _suite().encrypt(data_key, public_half, _WRAP_INFO + secret_id.bytes)
    return wrapped_key, ciphertext


def open_sealed(key: MasterKey, secret_id: UUID, wrapped_key: bytes, ciphertext: bytes) -> bytes:
    if len(ciphertext) <= NONCE_SIZE:
        raise ValueUndecryptable(_UNDECRYPTABLE)
    try:
        data_key = _suite().decrypt(wrapped_key, key.private_half(), _WRAP_INFO + secret_id.bytes)
    except (InvalidTag, ValueError):
        raise ValueUndecryptable(_UNDECRYPTABLE) from None
    if len(data_key) != DATA_KEY_SIZE:
        raise ValueUndecryptable(_UNDECRYPTABLE)
    nonce, sealed = ciphertext[:NONCE_SIZE], ciphertext[NONCE_SIZE:]
    try:
        return AESGCM(data_key).decrypt(nonce, sealed, _VALUE_AD + secret_id.bytes)
    except (InvalidTag, ValueError):
        raise ValueUndecryptable(_UNDECRYPTABLE) from None


def _label(purpose: str, bound_to: str) -> bytes:
    if purpose not in PURPOSES:
        raise ValueError("an unknown purpose")
    if not bound_to:
        raise ValueError("a sealed blob is bound to a row")
    return f"{purpose}:{bound_to}".encode()


def is_sealed_blob(blob: bytes | None) -> bool:
    """Whether a column holds a sealed blob, not an old value or nothing."""
    return blob is not None and len(blob) > _BLOB_HEADER_SIZE and blob.startswith(BLOB_MARKER)


def blob_key_id(blob: bytes) -> UUID:
    """The ID of the master key a blob was sealed to."""
    if not is_sealed_blob(blob):
        raise ValueUndecryptable(_UNDECRYPTABLE)
    return UUID(bytes=blob[len(BLOB_MARKER) : len(BLOB_MARKER) + _KEY_ID_SIZE])


def seal_blob(
    public_half: hpke.MLKEM1024P384PublicKey, vault_key_id: UUID, purpose: str, bound_to: str, value: bytes
) -> bytes:
    """Seals one value for one purpose of one row: marker, key ID, wrapped key length, wrapped key, nonce and
    ciphertext. The label purpose:row is bound into both layers."""
    label = _label(purpose, bound_to)
    if not 1 <= len(value) <= MAX_VALUE_SIZE:
        raise ValueTooLarge(f"a value is 1 byte to {MAX_VALUE_SIZE} bytes")
    data_key = os.urandom(DATA_KEY_SIZE)
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = nonce + AESGCM(data_key).encrypt(nonce, value, label)
    wrapped = _suite().encrypt(data_key, public_half, _BLOB_INFO + label)
    return BLOB_MARKER + vault_key_id.bytes + len(wrapped).to_bytes(_LENGTH_SIZE, "big") + wrapped + ciphertext


def open_blob(key: MasterKey, purpose: str, bound_to: str, blob: bytes) -> bytes:
    """Opens a sealed blob of this purpose and row. Any failure is ValueUndecryptable, whichever part failed."""
    try:
        label = _label(purpose, bound_to)
    except ValueError:
        raise ValueUndecryptable(_UNDECRYPTABLE) from None
    if not is_sealed_blob(blob):
        raise ValueUndecryptable(_UNDECRYPTABLE)
    length = int.from_bytes(blob[_BLOB_HEADER_SIZE - _LENGTH_SIZE : _BLOB_HEADER_SIZE], "big")
    wrapped = blob[_BLOB_HEADER_SIZE : _BLOB_HEADER_SIZE + length]
    ciphertext = blob[_BLOB_HEADER_SIZE + length :]
    if len(wrapped) != length or len(ciphertext) <= NONCE_SIZE:
        raise ValueUndecryptable(_UNDECRYPTABLE)
    try:
        data_key = _suite().decrypt(wrapped, key.private_half(), _BLOB_INFO + label)
    except (InvalidTag, ValueError):
        raise ValueUndecryptable(_UNDECRYPTABLE) from None
    if len(data_key) != DATA_KEY_SIZE:
        raise ValueUndecryptable(_UNDECRYPTABLE)
    nonce, sealed = ciphertext[:NONCE_SIZE], ciphertext[NONCE_SIZE:]
    try:
        return AESGCM(data_key).decrypt(nonce, sealed, label)
    except (InvalidTag, ValueError):
        raise ValueUndecryptable(_UNDECRYPTABLE) from None
