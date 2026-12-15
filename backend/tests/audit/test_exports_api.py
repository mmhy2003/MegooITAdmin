import hashlib
import io
import re
import tempfile
import zipfile
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from audit_helpers import put_event
from auth_helpers import events, signed_in
from conftest import owner_session
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from sqlalchemy import text
from vault_door_helpers import refusing_door

from app.audit import Actor, Target, export_format, manifest, reading
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.vault import export_key
from app.vault.door import use_door

ROUTE = "/api/audit/exports"
KEY_ROUTE = "/api/audit/export-key"
AUDITOR = "audrey@example.com"
OPERATOR = "otto@example.com"
MEMBERS = {"csv": "events.csv", "jsonl": "events.jsonl"}
TOKEN = "ghp_" + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJ"
DETAIL_KEYS = {"format", "filters", "q", "events", "sha256", "first_seq", "last_seq", "head_seq", "key_id"}


def unzip(response) -> dict[str, bytes]:
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        return {name: package.read(name) for name in package.namelist()}


def manifest_of(files: dict[str, bytes]) -> manifest.Manifest:
    return manifest.parse(files["manifest.json"])


def rows_of(files: dict[str, bytes]) -> list[tuple[int, bytes]]:
    m = manifest_of(files)
    return export_format.read_rows(m.events.format, io.BytesIO(files[m.events.file]))


async def export(client, fmt: str = "jsonl", reason: str | None = None, **params):
    params.setdefault("action", "server.changed")
    return await client.post(ROUTE, params=params, json={"format": fmt, "reason": reason})


@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
async def test_an_auditor_exports_the_filtered_events_as_csv_and_as_jsonl(api, clock, fmt):
    seeded = [await put_event(target=Target(type="server", id=str(uuid4()), name=f"web-0{i}")) for i in range(3)]
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await export(client, fmt)
    files = unzip(response)

    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    name = re.search(r'filename="([^"]+)"', response.headers["content-disposition"]).group(1)
    assert re.fullmatch(r"audit-export-\d{8}T\d{6}Z-[0-9a-f]{8}\.zip", name)
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        assert package.namelist() == [MEMBERS[fmt], "manifest.json", "manifest.sig", "public-key.pem", "README.txt"]
    m = manifest_of(files)
    assert name == manifest.package_name(m.export_id, datetime.fromisoformat(m.exported_at))
    rows = rows_of(files)
    assert rows == [(e.seq, e.hash) for e in seeded]
    assert m.events.count == 3 and m.events.format == fmt and m.events.file == MEMBERS[fmt]
    assert m.events.sha256 == hashlib.sha256(files[MEMBERS[fmt]]).hexdigest()
    assert (m.chain.first.seq, m.chain.first.hash) == (seeded[0].seq, seeded[0].hash.hex())
    assert (m.chain.last.seq, m.chain.last.hash) == (seeded[-1].seq, seeded[-1].hash.hex())
    assert m.chain.head.seq >= seeded[-1].seq
    assert m.exported_by.name == "audrey"
    async with SessionLocal() as session:
        keys = await export_key.public_keys(session)
    checks = manifest.check(m, files["manifest.json"], files["manifest.sig"], keys,
                            m.events.sha256, rows)
    assert [(c.name, c.ok) for c in checks] == [(n, True) for n in ("signature", "file", "count", "range", "hashes")]
    assert files["README.txt"].decode() == manifest.readme(MEMBERS[fmt])
    assert files["public-key.pem"].decode() == export_key.public_pem(keys[m.key.id])


async def test_the_fixed_actor_type_and_filters_select_the_events(api, clock):
    agent = await put_event(actor=Actor.agent(uuid4(), "ops", "gpt"))
    await put_event()
    await put_event(actor=Actor.agent(uuid4(), "ops", "gpt"), action="server.created")
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = unzip(await export(client, actor_type="agent"))

    assert rows_of(files) == [(agent.seq, agent.hash)]
    assert manifest_of(files).filters["actor_type"] == "agent"
    assert manifest_of(files).filters["action"] == "server.changed"


async def test_a_relative_range_is_resolved_in_the_manifest(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = unzip(await export(client, range="7d"))

    m = manifest_of(files)
    exported_at = datetime.fromisoformat(m.exported_at)
    assert m.filters["range"] == "custom"
    assert m.filters["until"] == m.exported_at
    assert datetime.fromisoformat(m.filters["since"]) == exported_at - timedelta(days=7)
    assert m.exported_at.endswith("Z") and len(m.exported_at) == len("2026-12-15T07:23:01.123Z")


async def test_events_written_during_the_build_stay_out(api, clock, monkeypatch):
    before = await put_event()
    written = []
    original = reading.ascending

    async def ascending(*args, **kwargs):
        written.append(await put_event())
        async for batch in original(*args, **kwargs):
            yield batch

    monkeypatch.setattr(reading, "ascending", ascending)
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = unzip(await export(client))

    m = manifest_of(files)
    assert written[0].seq > m.chain.head.seq
    assert rows_of(files) == [(before.seq, before.hash)]


async def test_an_export_with_no_events_is_signed(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = unzip(await export(client, action="nothing.happened"))

    m = manifest_of(files)
    assert rows_of(files) == []
    assert m.events.count == 0 and m.chain.first is None and m.chain.last is None
    assert m.chain.hashes_sha256 == hashlib.sha256(b"").hexdigest()
    async with SessionLocal() as session:
        keys = await export_key.public_keys(session)
    checks = manifest.check(m, files["manifest.json"], files["manifest.sig"], keys, m.events.sha256, [])
    assert all(c.ok for c in checks)


async def test_more_than_the_limit_is_refused_and_nothing_is_recorded(api, clock, monkeypatch):
    for _ in range(3):
        await put_event()
    monkeypatch.setattr(get_settings(), "audit_export_max_events", 2)
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await export(client)

    assert (response.status_code, response.json()) == (422, {"detail": "export_too_large"})
    assert await events("audit.exported") == []


async def test_an_events_file_over_the_size_limit_is_refused(api, clock, monkeypatch):
    await put_event(reason="x" * 2000)
    monkeypatch.setattr(type(get_settings()), "audit_export_max_bytes", lambda self: 1000)
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await export(client)

    assert (response.status_code, response.json()) == (422, {"detail": "export_too_large"})
    assert await events("audit.exported") == []


async def test_audit_exported_holds_its_detail_and_no_search_is_recorded(api, clock):
    first = await put_event()
    last = await put_event()
    async with signed_in(api, clock, AUDITOR, "auditor") as (auditor, client):
        files = unzip(await export(client, "csv", reason="quarterly review", q="server"))

    m = manifest_of(files)
    [exported] = await events("audit.exported")
    assert (exported.actor_type, exported.actor_id) == ("human", str(auditor.id))
    assert (exported.target_type, exported.target_id) == ("audit_export", str(m.export_id))
    assert exported.reason == "quarterly review"
    assert exported.result == "success"
    assert exported.mfa is True
    detail = exported.result_detail
    assert set(detail) == DETAIL_KEYS
    assert detail["format"] == "csv"
    assert detail["q"] == "server"
    assert "q" not in detail["filters"]
    assert detail["filters"] == {k: v for k, v in m.filters.items() if k != "q"}
    assert (detail["events"], detail["sha256"]) == (2, m.events.sha256)
    assert (detail["first_seq"], detail["last_seq"]) == (first.seq, last.seq)
    assert detail["head_seq"] == m.chain.head.seq
    assert detail["key_id"] == str(m.key.id)
    assert exported.seq > m.chain.head.seq, "audit.exported is never in its own export"
    assert await events("audit.searched") == []


async def test_an_empty_export_records_no_first_or_last(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        unzip(await export(client, action="nothing.happened"))

    [exported] = await events("audit.exported")
    assert exported.result_detail["events"] == 0
    assert (exported.result_detail["first_seq"], exported.result_detail["last_seq"]) == (None, None)
    assert exported.reason is None


async def test_a_secret_like_reason_and_search_text_are_masked(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        files = unzip(await export(client, reason=f"token {TOKEN}", q=TOKEN))

    m = manifest_of(files)
    assert TOKEN not in files["manifest.json"].decode()
    assert m.reason == "token [SECRET-LIKE]"
    assert m.filters["q"] == "[SECRET-LIKE]"
    [exported] = await events("audit.exported")
    assert exported.reason == "token [SECRET-LIKE]"
    assert exported.result_detail["q"] == "[SECRET-LIKE]"
    assert TOKEN not in str(exported.result_detail)


class OtherKeyDoor:
    """A stand-in door that signs with a key the platform does not hold, under the active key's ID."""

    def __init__(self, key_id) -> None:
        self.key_id = key_id

    async def sign_export(self, manifest_raw: bytes):
        return self.key_id, Ed25519PrivateKey.generate().sign(manifest_raw)


async def _refuse_door():
    use_door(refusing_door())


async def _no_key():
    async with owner_session() as session:
        await session.execute(text("DELETE FROM audit_export_keys"))
        await session.commit()


async def _other_key():
    async with SessionLocal() as session:
        active = await export_key.active_public(session)
    use_door(OtherKeyDoor(active.id))


@pytest.mark.parametrize("breaks", [_refuse_door, _no_key, _other_key], ids=["refusing door", "no key", "other key"])
async def test_signing_unavailable_records_nothing(api, clock, breaks):
    await put_event()
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        await breaks()  # after the sign-in, which asks the door too
        response = await export(client)

    assert (response.status_code, response.json()) == (503, {"detail": "signing_unavailable"})
    assert response.headers["content-type"] == "application/json"
    assert await events("audit.exported") == []


async def test_the_temporary_folder_is_removed_after_the_answer_and_after_a_refusal(api, clock, monkeypatch, tmp_path):
    folder = tmp_path / "tmp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    await put_event()
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        unzip(await export(client))
        assert list(folder.iterdir()) == []

        use_door(refusing_door())
        refused = await export(client)
        assert refused.status_code == 503
        assert list(folder.iterdir()) == []


async def test_others_than_the_owner_and_auditors_are_refused_with_access_denied(api, clock):
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        response = await export(client)

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    denied = await events("access.denied")
    assert [e.actor_id for e in denied] == [str(otto.id)]
    assert await events("audit.exported") == []


async def test_the_owner_exports_too(api, clock):
    await put_event()
    async with signed_in(api, clock, "olive@example.com", "owner") as (_, client):
        files = unzip(await export(client))
    assert manifest_of(files).events.count == 1


async def test_a_reason_over_500_characters_is_refused(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await export(client, reason="x" * 501)
        fine = await export(client, reason="x" * 500)

    assert response.status_code == 422
    assert fine.status_code == 200
    assert len(await events("audit.exported")) == 1


async def test_the_signing_key_is_shown_with_its_fingerprint_and_pem(api, clock):
    async with SessionLocal() as session:
        active = await export_key.active_public(session)
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await client.get(KEY_ROUTE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["id"], body["algorithm"]) == (str(active.id), "ed25519")
    assert re.fullmatch(r"SHA256:[0-9a-f]{64}", body["fingerprint"])
    assert body["fingerprint"] == export_key.fingerprint(active.public_key)
    assert load_pem_public_key(body["public_key_pem"].encode()).public_bytes_raw() == active.public_key
    assert datetime.fromisoformat(body["created_at"]) == active.created_at


async def test_no_key_answers_signing_unavailable(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        await _no_key()
        response = await client.get(KEY_ROUTE)

    assert (response.status_code, response.json()) == (503, {"detail": "signing_unavailable"})


async def test_an_operator_cannot_read_the_signing_key(api, clock):
    async with signed_in(api, clock, OPERATOR) as (_, client):
        response = await client.get(KEY_ROUTE)

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
