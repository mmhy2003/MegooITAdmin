"""MITA-52's done-when: an exported package verifies against its manifest through the real vault door, and each kind
of tamper fails, crossing the checks that name it."""

import csv
import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from uuid import uuid4

import pytest
from audit_helpers import put_event
from auth_helpers import signed_in
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.audit import Target, export_format, manifest
from app.vault import export_key

EXPORT_ROUTE = "/api/audit/exports"
VERIFY_ROUTE = "/api/audit/exports/verify"
AUDITOR = "audrey@example.com"
FORMULA = '=HYPERLINK("x")'
DASHED = "-rf"

Files = dict[str, bytes]


async def export(client, fmt: str) -> Files:
    response = await client.post(EXPORT_ROUTE, params={"action": "server.changed"}, json={"format": fmt})
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        return {name: package.read(name) for name in package.namelist()}


def rezip(files: Files) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for name, data in files.items():
            zipped.writestr(name, data)
    return out.getvalue()


async def verify(client, files: Files) -> dict:
    response = await client.post(VERIFY_ROUTE, content=rezip(files), headers={"content-type": "application/zip"})
    assert response.status_code == 200, response.text
    return response.json()


def crossed(body: dict) -> set[str]:
    return {c["name"] for c in body["checks"] if not c["ok"]}


def split(fmt: str, data: bytes) -> tuple[list[bytes], list[bytes]]:
    """The events file's header lines (CSV's one, none in JSON Lines) and its rows, each with its line break."""
    lines = data.splitlines(keepends=True)
    return (lines[:1], lines[1:]) if fmt == "csv" else ([], lines)


def with_rows(files: Files, change: Callable[[list[bytes]], list[bytes]]) -> Files:
    m = manifest.parse(files["manifest.json"])
    head, rows = split(m.events.format, files[m.events.file])
    return {**files, m.events.file: b"".join(head + change(rows))}


def one_byte_changed(files: Files, other: Files) -> Files:
    m = manifest.parse(files["manifest.json"])
    return {**files, m.events.file: files[m.events.file].replace(b"Alice", b"Alicf", 1)}


def a_row_removed(files: Files, other: Files) -> Files:
    return with_rows(files, lambda rows: rows[:-1])


def two_rows_reordered(files: Files, other: Files) -> Files:
    return with_rows(files, lambda rows: [rows[1], rows[0], *rows[2:]])


def count_changed_signature_kept(files: Files, other: Files) -> Files:
    """A row removed, and the manifest rewritten to match it everywhere, but under the old signature."""
    shorter = a_row_removed(files, other)
    m = manifest.parse(files["manifest.json"])
    data = shorter[m.events.file]
    rows = export_format.read_rows(m.events.format, io.BytesIO(data))
    last = manifest.Ref(seq=rows[-1][0], hash=rows[-1][1].hex())
    events = m.events.model_copy(update={"count": len(rows), "sha256": hashlib.sha256(data).hexdigest()})
    chain = m.chain.model_copy(update={"last": last, "hashes_sha256": manifest.hashes_sha256(h for _, h in rows)})
    forged = m.model_copy(update={"events": events, "chain": chain})
    return {**shorter, "manifest.json": manifest.manifest_bytes(forged)}


def another_manifests_signature(files: Files, other: Files) -> Files:
    return {**files, "manifest.sig": other["manifest.sig"]}


def signed_by_another_key(files: Files, other: Files) -> Files:
    stranger = Ed25519PrivateKey.generate()
    m = manifest.parse(files["manifest.json"])
    key = manifest.KeyPart(id=uuid4(), algorithm="ed25519",
                           fingerprint=export_key.fingerprint(stranger.public_key().public_bytes_raw()))
    raw = manifest.manifest_bytes(m.model_copy(update={"key": key}))
    return {**files, "manifest.json": raw, "manifest.sig": stranger.sign(raw)}


TAMPERS = [
    (one_byte_changed, {"file"}),
    (a_row_removed, {"file", "count", "range", "hashes"}),
    (two_rows_reordered, {"file", "range", "hashes"}),
    (count_changed_signature_kept, {"signature"}),
    (another_manifests_signature, {"signature"}),
    (signed_by_another_key, {"signature"}),
]


@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
async def test_an_export_verifies_against_its_manifest_and_a_tampered_one_fails(api, clock, fmt):
    await put_event(reason=FORMULA)
    # A change is a JSON object, whose CSV cell starts with "{": the dash starts the target's name, a text cell.
    await put_event(target=Target(type="server", id=str(uuid4()), name=DASHED), change={"args": DASHED})
    for _ in range(4):
        await put_event()

    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = await export(client, fmt)
        other = await export(client, fmt)
        passed = await verify(client, files)
        tampered = {tamper.__name__: await verify(client, tamper(dict(files), other)) for tamper, _ in TAMPERS}

    assert passed["ok"] is True, passed
    assert passed["manifest"]["events"]["count"] == 6
    for tamper, expected in TAMPERS:
        body = tampered[tamper.__name__]
        assert body["ok"] is False, tamper.__name__
        assert crossed(body) == expected, (tamper.__name__, body["checks"])
    signature = tampered["signed_by_another_key"]["checks"][0]
    assert "does not know" in signature["detail"]

    m = manifest.parse(files["manifest.json"])
    data = files[m.events.file]
    if fmt == "csv":
        cells = {cell for row in csv.reader(io.StringIO(data.decode())) for cell in row}
        assert "'" + FORMULA in cells and "'" + DASHED in cells
        assert FORMULA not in cells and DASHED not in cells
    else:
        lines = [json.loads(line) for line in data.splitlines()]
        assert FORMULA in [line.get("reason") for line in lines]
        assert DASHED in [line.get("target_name") for line in lines]
        assert {"args": DASHED} in [line.get("change") for line in lines]
