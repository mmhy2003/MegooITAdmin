import io
import struct
import tempfile
import zipfile
from uuid import uuid4

import pytest
from audit_helpers import put_event
from auth_helpers import events, signed_in
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.audit import manifest
from app.core.config import get_settings
from app.vault import export_key

EXPORT_ROUTE = "/api/audit/exports"
ROUTE = "/api/audit/exports/verify"
AUDITOR = "audrey@example.com"
OPERATOR = "otto@example.com"
NAMES = ["signature", "file", "count", "range", "hashes"]


async def package(client, fmt: str = "jsonl") -> bytes:
    """A real package of the seeded events, exported through the route."""
    response = await client.post(EXPORT_ROUTE, params={"action": "server.changed"}, json={"format": fmt})
    assert response.status_code == 200, response.text
    return response.content


def unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zipped:
        return {name: zipped.read(name) for name in zipped.namelist()}


def rezip(files: dict[str, bytes]) -> bytes:
    """The zip that is sent: the members in the order given."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for name, data in files.items():
            zipped.writestr(name, data)
    return out.getvalue()


async def verify(client, body):
    return await client.post(ROUTE, content=body, headers={"content-type": "application/zip"})


async def seeded_package(client, fmt: str = "jsonl") -> dict[str, bytes]:
    for _ in range(3):
        await put_event()
    return unzip(await package(client, fmt))


def checks_of(response) -> dict[str, bool]:
    return {c["name"]: c["ok"] for c in response.json()["checks"]}


@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
async def test_a_package_passes_and_is_recorded(api, clock, fmt):
    async with signed_in(api, clock, AUDITOR, "auditor") as (auditor, client):
        for _ in range(3):
            await put_event()
        data = await package(client, fmt)
        response = await verify(client, data)

    assert response.status_code == 200, response.text
    body = response.json()
    m = manifest.parse(unzip(data)["manifest.json"])
    assert body["ok"] is True
    assert [c["name"] for c in body["checks"]] == NAMES
    assert all(c["ok"] for c in body["checks"])
    assert body["manifest"]["export_id"] == str(m.export_id)
    assert body["manifest"]["events"] == {"file": m.events.file, "format": fmt, "count": 3, "sha256": m.events.sha256}
    assert body["manifest"]["chain"]["last"]["seq"] == m.chain.last.seq
    assert body["manifest"]["key"]["fingerprint"] == m.key.fingerprint
    assert body["manifest"]["exported_by"] == {"id": str(auditor.id), "name": "audrey"}
    [verified] = await events("audit.export_verified")
    assert (verified.actor_type, verified.actor_id) == ("human", str(auditor.id))
    assert verified.result == "success"
    assert (verified.target_type, verified.target_id) == ("audit_export", str(m.export_id))
    assert verified.result_detail == {"checks": dict.fromkeys(NAMES, True), "key_id": str(m.key.id)}


async def test_a_changed_file_fails_and_is_recorded_as_a_failure(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = await seeded_package(client)
        files["events.jsonl"] = files["events.jsonl"].replace(b'"server.changed"', b'"server.removed"', 1)
        response = await verify(client, rezip(files))

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False
    assert checks_of(response) == {"signature": True, "file": False, "count": True, "range": True, "hashes": True}
    [verified] = await events("audit.export_verified")
    assert verified.result == "failure"
    assert verified.result_detail["checks"]["file"] is False


async def test_a_body_over_the_limit_is_413(api, clock, monkeypatch):
    monkeypatch.setattr(get_settings(), "audit_export_max_mb", 1)
    limit = 1024 * 1024

    async def stream():
        for _ in range(17):
            yield b"a" * (64 * 1024)

    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        by_length = await verify(client, b"a" * (limit + 1))
        by_stream = await verify(client, stream())

    assert (by_length.status_code, by_length.json()) == (413, {"detail": "package_too_large"})
    assert (by_stream.status_code, by_stream.json()) == (413, {"detail": "package_too_large"})
    assert await events("audit.export_verified") == []


def _without(name: str):
    def change(files: dict[str, bytes]) -> bytes:
        files.pop(name)
        return rezip(files)

    return change


def _not_a_zip(files: dict[str, bytes]) -> bytes:
    return b"this is not a zip file"


def _manifest_over_64_kib(files: dict[str, bytes]) -> bytes:
    files["manifest.json"] = files["manifest.json"] + b" " * manifest.MAX_MANIFEST
    return rezip(files)


def _another_format(files: dict[str, bytes]) -> bytes:
    files["manifest.json"] = files["manifest.json"].replace(manifest.FORMAT.encode(), b"megooitadmin.audit-export.v2")
    return rezip(files)


def _events_member_over_the_limit(files: dict[str, bytes]) -> bytes:
    files["events.jsonl"] = b"a" * (256 * 1024)
    return rezip(files)


def _events_member_larger_than_it_declares(files: dict[str, bytes]) -> bytes:
    files["events.jsonl"] = b"a" * (256 * 1024)
    return _declaring(rezip(files), "events.jsonl", 10)


def _declaring(data: bytes, name: str, size: int) -> bytes:
    """The zip with the member's uncompressed size changed to `size` in its local and central headers."""
    patched = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(data)) as zipped:
        local = zipped.getinfo(name).header_offset
    struct.pack_into("<I", patched, local + 22, size)
    at = data.find(b"PK\x01\x02")
    while at != -1:
        length = struct.unpack_from("<H", data, at + 28)[0]
        if data[at + 46 : at + 46 + length] == name.encode():
            struct.pack_into("<I", patched, at + 24, size)
        at = data.find(b"PK\x01\x02", at + 46)
    return bytes(patched)


@pytest.mark.parametrize(
    ("change", "names_the_export"),
    [
        (_not_a_zip, False),
        (_without("manifest.json"), False),
        (_without("manifest.sig"), False),
        (_without("events.jsonl"), True),
        (_manifest_over_64_kib, False),
        (_another_format, False),
        (_events_member_over_the_limit, True),
        (_events_member_larger_than_it_declares, True),
    ],
    ids=[
        "not a zip",
        "no manifest",
        "no signature",
        "no events file",
        "manifest over 64 KiB",
        "another format",
        "events member over the limit",
        "events member larger than it declares",
    ],
)
async def test_what_is_not_an_export_is_refused_and_recorded(api, clock, monkeypatch, change, names_the_export):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = await seeded_package(client)
        export_id = str(manifest.parse(files["manifest.json"]).export_id)
        monkeypatch.setattr(type(get_settings()), "audit_export_max_bytes", lambda self: 64 * 1024)
        response = await verify(client, change(files))

    assert (response.status_code, response.json()) == (422, {"detail": "not_an_export"})
    [verified] = await events("audit.export_verified")
    assert verified.result == "failure"
    assert verified.result_detail == {"refused": "not_an_export"}
    if names_the_export:
        assert (verified.target_type, verified.target_id) == ("audit_export", export_id)
    else:
        assert verified.target_type is None


async def test_an_unknown_key_fails_signature_and_runs_the_other_checks(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = await seeded_package(client)
        stranger = Ed25519PrivateKey.generate()
        m = manifest.parse(files["manifest.json"])
        key = manifest.KeyPart(id=uuid4(), algorithm="ed25519",
                               fingerprint=export_key.fingerprint(stranger.public_key().public_bytes_raw()))
        raw = manifest.manifest_bytes(m.model_copy(update={"key": key}))
        files["manifest.json"], files["manifest.sig"] = raw, stranger.sign(raw)
        response = await verify(client, rezip(files))

    assert response.status_code == 200, response.text
    signature, *others = response.json()["checks"]
    assert (signature["ok"], signature["detail"]) == (False, "signed by a key this platform does not know")
    assert all(c["ok"] for c in others)
    [verified] = await events("audit.export_verified")
    assert verified.result == "failure"
    assert verified.result_detail["key_id"] == str(key.id)


async def test_the_packages_own_public_key_is_ignored(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = await seeded_package(client)
        other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        files["public-key.pem"] = export_key.public_pem(other).encode()
        passing = await verify(client, rezip(files))
        files["public-key.pem"] = b"not a key at all"
        broken = await verify(client, rezip(files))

    assert passing.json()["ok"] is True
    assert broken.json()["ok"] is True


async def test_unreadable_rows_fail_count_range_and_hashes(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = await seeded_package(client, "csv")
        files["events.csv"] = b"not,the,columns\n1,2,3\n"
        response = await verify(client, rezip(files))

    assert response.status_code == 200, response.text
    checks = {c["name"]: c for c in response.json()["checks"]}
    for name in ("count", "range", "hashes"):
        assert (checks[name]["ok"], checks[name]["detail"]) == (False, "the events file's rows cannot be read")
    assert checks["signature"]["ok"] is True


async def test_the_temporary_folder_is_removed_after_a_pass_and_after_a_refusal(api, clock, monkeypatch, tmp_path):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        data = await package(client)
        folder = tmp_path / "tmp"
        folder.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(folder))
        assert (await verify(client, data)).status_code == 200
        assert list(folder.iterdir()) == []
        assert (await verify(client, b"not a zip")).status_code == 422
        assert list(folder.iterdir()) == []


async def test_an_operator_is_refused(api, clock):
    async with signed_in(api, clock, OPERATOR) as (_, client):
        response = await verify(client, b"anything")

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert await events("audit.export_verified") == []
