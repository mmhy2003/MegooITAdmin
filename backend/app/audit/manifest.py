"""The manifest of an audit export: what the package holds and where its events sit in the hash chain, and the five
checks that prove a package against it.

The platform signs the manifest's exact bytes, so manifest_bytes() must give the same bytes for the same manifest.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

FORMAT = "megooitadmin.audit-export.v1"
MAX_MANIFEST = 64 * 1024

_HEX64 = r"^[0-9a-f]{64}$"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Ref(_Frozen):
    """One exported event: its number and hash."""

    seq: int = Field(ge=1)
    hash: str = Field(pattern=_HEX64)


class HeadRef(_Frozen):
    """The chain's head when the export was made; an empty log has head seq 0."""

    seq: int = Field(ge=0)
    hash: str = Field(pattern=_HEX64)


class ChainPart(_Frozen):
    """Where the exported events sit in the chain: first and last are both None for an empty export, or neither."""

    head: HeadRef
    first: Ref | None
    last: Ref | None
    hashes_sha256: str = Field(pattern=_HEX64)

    @model_validator(mode="after")
    def _both_ends_or_neither(self) -> "ChainPart":
        if (self.first is None) != (self.last is None):
            raise ValueError("a chain range names both its first and last event, or neither")
        return self


class EventsPart(_Frozen):
    file: Literal["events.csv", "events.jsonl"]
    format: Literal["csv", "jsonl"]
    count: int = Field(ge=0)
    sha256: str = Field(pattern=_HEX64)


class KeyPart(_Frozen):
    id: UUID
    algorithm: Literal["ed25519"]
    fingerprint: str


class ExportedBy(_Frozen):
    id: str
    name: str


class Manifest(_Frozen):
    format: Literal["megooitadmin.audit-export.v1"]
    export_id: UUID
    exported_at: str
    exported_by: ExportedBy
    reason: str | None
    filters: dict[str, Any]
    events: EventsPart
    chain: ChainPart
    key: KeyPart


class NotAManifest(ValueError):
    """Bytes that are not a manifest of this format."""


def manifest_bytes(m: Manifest) -> bytes:
    """The manifest as UTF-8 JSON with sorted keys, indented, ending in a newline: the bytes the platform signs."""
    return json.dumps(m.model_dump(mode="json"), sort_keys=True, indent=2, ensure_ascii=False).encode() + b"\n"


def parse(data: bytes) -> Manifest:
    if len(data) > MAX_MANIFEST:
        raise NotAManifest(f"a manifest is at most {MAX_MANIFEST} bytes")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise NotAManifest("a manifest is UTF-8 JSON") from e
    if not isinstance(document, dict):
        raise NotAManifest("a manifest is a JSON object")
    try:
        return Manifest.model_validate(document)
    except ValidationError as e:
        raise NotAManifest("the manifest does not hold what this format states") from e


def hashes_sha256(hashes: Iterable[bytes]) -> str:
    """The SHA-256 of the events' 32-byte hashes concatenated in file order, as hex."""
    digest = hashlib.sha256()
    for h in hashes:
        digest.update(h)
    return digest.hexdigest()


def fingerprint(public_raw: bytes) -> str:
    """How a person tells signing keys apart: the hex SHA-256 of the raw public key."""
    return "SHA256:" + hashlib.sha256(public_raw).hexdigest()


CheckName = Literal["signature", "file", "count", "range", "hashes"]


@dataclass(frozen=True)
class Check:
    name: CheckName
    ok: bool
    detail: str


_UNREADABLE = "the events file's rows cannot be read"


def _signature(m: Manifest, manifest_raw: bytes, signature: bytes, keys: Mapping[UUID, bytes]) -> Check:
    key = keys.get(m.key.id)
    if key is None:
        return Check("signature", False, "signed by a key this platform does not know")
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, manifest_raw)
    except InvalidSignature:
        return Check("signature", False, "the signature does not match the manifest")
    return Check("signature", True, f"signed by {fingerprint(key)}")


def _file(m: Manifest, file_sha256: str) -> Check:
    if file_sha256 == m.events.sha256:
        return Check("file", True, "the events file is the one the manifest names")
    return Check("file", False, f"the events file's SHA-256 is {file_sha256}, the manifest says {m.events.sha256}")


def _count(m: Manifest, rows: Sequence[tuple[int, bytes]]) -> Check:
    if len(rows) == m.events.count:
        return Check("count", True, f"{len(rows):,} events")
    return Check("count", False, f"{len(rows):,} in the file, the manifest says {m.events.count:,}")


def _end(which: str, found: tuple[int, bytes], stated: Ref) -> str | None:
    """What differs between an end of the file and the manifest's, or None when they are the same.

    The file's rows are compared as they are, not as a Ref: a tampered file may hold any event number.
    """
    seq, h = found
    if seq != stated.seq:
        return f"the {which} event is {seq}, the manifest says {stated.seq}"
    if h.hex() != stated.hash:
        return f"the {which} event's hash differs from the manifest's"
    return None


def _range(m: Manifest, rows: Sequence[tuple[int, bytes]]) -> Check:
    first, last = m.chain.first, m.chain.last
    if first is None or last is None:
        if not rows:
            return Check("range", True, "no events")
        return Check("range", False,
                     f"the file holds events {rows[0][0]} to {rows[-1][0]}, the manifest says it holds none")
    if not rows:
        return Check("range", False, f"the file holds no events, the manifest says {first.seq} to {last.seq}")
    differs = _end("first", rows[0], first) or _end("last", rows[-1], last)
    if differs:
        return Check("range", False, differs)
    return Check("range", True, f"events {first.seq} to {last.seq}")


def _hashes(m: Manifest, rows: Sequence[tuple[int, bytes]]) -> Check:
    if hashes_sha256(h for _, h in rows) == m.chain.hashes_sha256:
        return Check("hashes", True, "every event's hash matches")
    return Check("hashes", False, "the events' hashes differ from the manifest's digest")


def check(m: Manifest, manifest_raw: bytes, signature: bytes, keys: Mapping[UUID, bytes],
          file_sha256: str, rows: Sequence[tuple[int, bytes]] | None) -> list[Check]:
    """The five checks of a package against its manifest, always all five and in this order.

    rows is None when the events file's rows cannot be read; count, range and hashes then fail.
    """
    if rows is None:
        tail = [Check(name, False, _UNREADABLE) for name in ("count", "range", "hashes")]
    else:
        tail = [_count(m, rows), _range(m, rows), _hashes(m, rows)]
    return [_signature(m, manifest_raw, signature, keys), _file(m, file_sha256), *tail]


_README = """\
MegooITAdmin audit export

This package holds:
  {events_file}the exported events, oldest first
  manifest.json     what the export holds: who exported it, when, the filters, the number of events, the events
                    file's SHA-256 and the hash-chain range
  manifest.sig      the platform's Ed25519 signature of manifest.json's exact bytes
  public-key.pem    a copy of the platform's public signing key, for convenience

Check it with standard tools:
  1. sha256sum {events_name}
     The hash must equal "sha256" under "events" in manifest.json.
  2. openssl pkeyutl -verify -pubin -inkey platform-key.pem -rawin -in manifest.json -sigfile manifest.sig
     It must print "Signature Verified Successfully". -rawin is needed on OpenSSL 3.0 to 3.4.

Use the public key you download from the platform (Audit page, Export, Signing key), not the copy in this package:
anyone who changed the package could have changed that copy too.

In CSV, a cell that starts with =, +, -, @, a tab, a carriage return or an apostrophe has an apostrophe added in
front, so a spreadsheet does not run it as a formula. Remove that one apostrophe to get the text as recorded. The
JSON Lines file always holds the text exactly as recorded.

A pass proves that the platform signed this manifest, that the events file is the one it names, and (in the app's
Verify) that the file holds exactly the number, range and hashes of events the manifest states. It does not compare
the events with the audit log as it is today: the audit log's own chain check does that.
"""


def readme(events_file: str) -> str:
    """README.txt of a package whose events file is events_file."""
    return _README.format(events_file=events_file.ljust(18), events_name=events_file)


def package_name(export_id: UUID, exported_at: datetime) -> str:
    """The .zip's file name: when it was exported, in UTC, and the start of its ID."""
    return f"audit-export-{exported_at.astimezone(UTC):%Y%m%dT%H%M%SZ}-{str(export_id)[:8]}.zip"
