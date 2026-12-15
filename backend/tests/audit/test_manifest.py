import hashlib
import json
import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.audit.manifest import (
    FORMAT,
    MAX_MANIFEST,
    ChainPart,
    EventsPart,
    ExportedBy,
    HeadRef,
    KeyPart,
    Manifest,
    NotAManifest,
    Ref,
    check,
    fingerprint,
    hashes_sha256,
    manifest_bytes,
    package_name,
    parse,
    readme,
)

NAMES = ["signature", "file", "count", "range", "hashes"]

private = Ed25519PrivateKey.generate()
public_raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
key_id = uuid4()
keys = {key_id: public_raw}


def ref(row: tuple[int, bytes]) -> Ref:
    return Ref(seq=row[0], hash=row[1].hex())


def manifest(rows: list[tuple[int, bytes]], file_sha256: str = "ab" * 32, **fields) -> Manifest:
    """A manifest stating exactly these rows."""
    return Manifest(
        format=FORMAT,
        export_id=uuid4(),
        exported_at="2026-12-15T07:23:01.123Z",
        exported_by=ExportedBy(id="7", name="Alice"),
        reason=fields.pop("reason", "quarterly review"),
        filters={"range": "custom", "since": "2026-12-01T00:00:00.000Z", "until": "2026-12-15T07:23:01.123Z"},
        events=EventsPart(file="events.jsonl", format="jsonl", count=len(rows), sha256=file_sha256),
        chain=ChainPart(
            head=HeadRef(seq=rows[-1][0] + 5 if rows else 0, hash="cd" * 32),
            first=ref(rows[0]) if rows else None,
            last=ref(rows[-1]) if rows else None,
            hashes_sha256=hashes_sha256(h for _, h in rows),
        ),
        key=KeyPart(id=fields.pop("key", key_id), algorithm="ed25519", fingerprint=fingerprint(public_raw)),
        **fields,
    )


def some_rows(n: int = 3) -> list[tuple[int, bytes]]:
    return [(seq, os.urandom(32)) for seq in range(10, 10 + n)]


def run(m: Manifest, rows, file_sha256: str | None = None, signature: bytes | None = None, keys=keys) -> dict:
    """The checks of a package, by name, in the order they came."""
    raw = manifest_bytes(m)
    checks = check(m, raw, private.sign(raw) if signature is None else signature, keys,
                   m.events.sha256 if file_sha256 is None else file_sha256, rows)
    assert [c.name for c in checks] == NAMES
    return {c.name: c for c in checks}


def oks(checks: dict) -> dict[str, bool]:
    return {name: c.ok for name, c in checks.items()}


def test_the_bytes_are_sorted_indented_and_stable():
    m = manifest(some_rows())

    raw = manifest_bytes(m)

    assert raw == manifest_bytes(m)
    assert raw.endswith(b"}\n")
    assert raw.decode() == json.dumps(json.loads(raw), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    assert parse(raw) == m


def test_the_bytes_keep_text_as_utf_8():
    raw = manifest_bytes(manifest(some_rows(), reason="Überprüfung"))

    assert "Überprüfung".encode() in raw


@pytest.mark.parametrize(
    "data",
    [
        b" " * MAX_MANIFEST + manifest_bytes(manifest(some_rows())),
        b'{"format": "\xff"}',
        b"[]",
        b"{",
        manifest_bytes(manifest(some_rows())).replace(FORMAT.encode(), b"megooitadmin.audit-export.v2"),
        json.dumps({**json.loads(manifest_bytes(manifest(some_rows()))), "extra": 1}).encode(),
        json.dumps({k: v for k, v in json.loads(manifest_bytes(manifest(some_rows()))).items()
                    if k != "chain"}).encode(),
    ],
    ids=["oversize", "bad-utf-8", "array", "not-json", "another-format", "extra-field", "no-chain"],
)
def test_parse_refuses(data):
    with pytest.raises(NotAManifest):
        parse(data)


def test_hashes_sha256_is_the_sha256_of_the_concatenated_hashes():
    hashes = [os.urandom(32) for _ in range(3)]

    assert hashes_sha256(iter(hashes)) == hashlib.sha256(b"".join(hashes)).hexdigest()


def test_fingerprint():
    assert fingerprint(public_raw) == "SHA256:" + hashlib.sha256(public_raw).hexdigest()


def test_a_matching_package_passes_all_five_checks():
    rows = some_rows()

    checks = run(manifest(rows), rows)

    assert all(c.ok for c in checks.values())
    assert checks["signature"].detail == f"signed by {fingerprint(public_raw)}"
    assert checks["file"].detail == "the events file is the one the manifest names"
    assert checks["count"].detail == "3 events"
    assert checks["hashes"].detail == "every event's hash matches"


def test_another_signature_fails_signature_alone():
    rows = some_rows()
    m = manifest(rows)

    checks = run(m, rows, signature=Ed25519PrivateKey.generate().sign(manifest_bytes(m)))

    assert oks(checks) == {"signature": False, "file": True, "count": True, "range": True, "hashes": True}
    assert checks["signature"].detail == "the signature does not match the manifest"


def test_a_changed_manifest_fails_signature():
    rows = some_rows()
    m = manifest(rows)
    raw = manifest_bytes(m)

    checks = check(m, raw.replace(b"Alice", b"Mallory"), private.sign(raw), keys, m.events.sha256, rows)

    assert [c.ok for c in checks] == [False, True, True, True, True]


def test_an_unknown_key_fails_signature_alone():
    rows = some_rows()

    checks = run(manifest(rows, key=uuid4()), rows)

    assert oks(checks) == {"signature": False, "file": True, "count": True, "range": True, "hashes": True}
    assert checks["signature"].detail == "signed by a key this platform does not know"


def test_another_file_fails_file_alone():
    rows = some_rows()
    m = manifest(rows)

    checks = run(m, rows, file_sha256="ef" * 32)

    assert oks(checks) == {"signature": True, "file": False, "count": True, "range": True, "hashes": True}
    assert checks["file"].detail == f"the events file's SHA-256 is {'ef' * 32}, the manifest says {'ab' * 32}"


def test_a_removed_row_fails_count_range_and_hashes():
    rows = some_rows(2)

    checks = run(manifest(rows), rows[:1])

    assert oks(checks) == {"signature": True, "file": True, "count": False, "range": False, "hashes": False}
    assert checks["count"].detail == "1 in the file, the manifest says 2"
    assert checks["range"].detail == "the last event is 10, the manifest says 11"
    assert checks["hashes"].detail == "the events' hashes differ from the manifest's digest"


def test_the_count_detail_groups_thousands():
    rows = some_rows(1)

    checks = run(manifest(rows * 4812), rows * 4811)

    assert checks["count"].detail == "4,811 in the file, the manifest says 4,812"


def test_two_swapped_rows_fail_range_and_hashes():
    rows = some_rows(2)

    checks = run(manifest(rows), [rows[1], rows[0]])

    assert oks(checks) == {"signature": True, "file": True, "count": True, "range": False, "hashes": False}
    assert checks["range"].detail == "the first event is 11, the manifest says 10"


def test_a_changed_hash_at_an_end_fails_range():
    rows = some_rows(2)

    checks = run(manifest(rows), [rows[0], (rows[1][0], os.urandom(32))])

    assert checks["range"].ok is False
    assert checks["range"].detail == "the last event's hash differs from the manifest's"


@pytest.mark.parametrize("seq", [0, -1], ids=["zero", "negative"])
@pytest.mark.parametrize("end", ["first", "last"])
def test_an_event_number_below_one_at_an_end_fails_range(seq, end):
    rows = some_rows(2)
    tampered = [(seq, rows[0][1]), rows[1]] if end == "first" else [rows[0], (seq, rows[1][1])]

    checks = run(manifest(rows), tampered)

    assert oks(checks) == {"signature": True, "file": True, "count": True, "range": False, "hashes": True}
    stated = rows[0][0] if end == "first" else rows[1][0]
    assert checks["range"].detail == f"the {end} event is {seq}, the manifest says {stated}"


def test_a_chain_names_both_ends_or_neither():
    data = json.loads(manifest_bytes(manifest(some_rows())))
    data["chain"]["last"] = None

    with pytest.raises(NotAManifest):
        parse(json.dumps(data).encode())


def test_rows_in_a_file_the_manifest_says_is_empty_fail_range():
    rows = some_rows(1)

    checks = run(manifest([]), rows)

    assert checks["range"].detail == "the file holds events 10 to 10, the manifest says it holds none"


def test_no_rows_where_the_manifest_names_some_fail_range():
    checks = run(manifest(some_rows(2)), [])

    assert checks["range"].detail == "the file holds no events, the manifest says 10 to 11"


def test_unreadable_rows_fail_count_range_and_hashes():
    rows = some_rows()

    checks = run(manifest(rows), None)

    assert oks(checks) == {"signature": True, "file": True, "count": False, "range": False, "hashes": False}
    assert all("cannot be read" in checks[name].detail for name in ("count", "range", "hashes"))


def test_an_empty_export_passes():
    m = manifest([])

    checks = run(m, [])

    assert m.events.count == 0
    assert m.chain.first is None and m.chain.last is None
    assert m.chain.hashes_sha256 == hashlib.sha256(b"").hexdigest()
    assert all(c.ok for c in checks.values())


def test_package_name():
    export_id = UUID("12345678-9abc-4def-8123-456789abcdef")

    assert (package_name(export_id, datetime(2026, 12, 15, 7, 23, 1, tzinfo=UTC))
            == "audit-export-20261215T072301Z-12345678.zip")


def test_the_readme_names_the_events_file_and_both_commands():
    text = readme("events.csv")

    assert "  events.csv        the exported events, oldest first" in text
    assert "sha256sum events.csv" in text
    assert ("openssl pkeyutl -verify -pubin -inkey platform-key.pem -rawin -in manifest.json -sigfile manifest.sig"
            in text)
    assert "<events file>" not in text
