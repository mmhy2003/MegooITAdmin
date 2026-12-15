"""Audit exports: a package of the events a search finds, signed by the executor, and the check of one uploaded.

A package is built whole in a temporary folder before anything is sent: the manifest needs the finished events file's
hash, and audit.exported is recorded and committed before the answer goes out.
"""

import asyncio
import csv
import hashlib
import io
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException, Request
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.audit import export_format, reading
from app.audit.actions import AUDIT_EXPORTED
from app.audit.chain import time_text
from app.audit.events import Event, Target
from app.audit.http import source_of
from app.audit.manifest import (
    FORMAT,
    ChainPart,
    EventsPart,
    ExportedBy,
    HeadRef,
    KeyPart,
    Manifest,
    Ref,
    manifest_bytes,
    package_name,
    readme,
)
from app.audit.models import AuditChainHead
from app.audit.schemas import ExportIn
from app.audit.writer import AuditChainBusy, record
from app.auth.models import User
from app.auth.service import actor_of
from app.core.config import get_settings
from app.vault import export_key, secret_scan
from app.vault.crypto import VaultError
from app.vault.door import door

CHUNK = 1024 * 1024


@dataclass(frozen=True)
class Package:
    """A built package: the temporary folder that holds it, the .zip's path and the name it is downloaded as."""

    folder: Path
    path: Path
    name: str


@dataclass
class _Written:
    """What writing the events file saw: the number of events, the first and last, and the digest of their hashes."""

    count: int = 0
    first: Ref | None = None
    last: Ref | None = None
    digest: Any = field(default_factory=hashlib.sha256)


async def export(
    db: AsyncSession, request: Request, user: User, access: Access, f: reading.Filters, body: ExportIn
) -> Package:
    """Builds, signs and records the package of the events the filters find, numbered up to the chain's head when
    the export starts. Too many events or too large a file: 422 export_too_large. No signing key, a door that does
    not answer, or a signature that does not check: 503 signing_unavailable. Nothing is recorded on a refusal."""
    settings = get_settings()
    now = datetime.now(UTC)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    since, until = reading.window(f, now)
    fixed = f.model_copy(update={"range": "custom", "since": since, "until": until or now})
    masked_q = secret_scan.mask(f.q)[0] if f.q else None
    reason = secret_scan.mask(body.reason)[0] if body.reason else None
    key = await export_key.active_public(db)
    if key is None:
        raise HTTPException(503, "signing_unavailable")
    # populate_existing: a head row this session already holds is read again, not reused.
    head = (
        await db.execute(
            select(AuditChainHead).where(AuditChainHead.id == 1).execution_options(populate_existing=True)
        )
    ).scalar_one()
    if await reading.count(db, access, fixed, head.seq, now=now) > settings.audit_export_max_events:
        raise HTTPException(422, "export_too_large")
    folder = Path(tempfile.mkdtemp(prefix="audit-export-"))
    try:
        fmt = body.format
        events_file = "events.csv" if fmt == "csv" else "events.jsonl"
        events_path = folder / events_file
        written = await _write_events(db, access, fixed, head.seq, now, fmt, events_path,
                                      settings.audit_export_max_bytes())
        file_sha256 = await asyncio.to_thread(_sha256, events_path)
        filters = fixed.model_dump(by_alias=True, exclude_none=True, mode="json")
        filters["since"] = time_text(fixed.since)
        filters["until"] = time_text(fixed.until)
        if masked_q is not None:
            filters["q"] = masked_q
        m = Manifest(
            format=FORMAT,
            export_id=uuid4(),
            exported_at=time_text(now),
            exported_by=ExportedBy(id=str(user.id), name=user.name),
            reason=reason,
            filters=filters,
            events=EventsPart(file=events_file, format=fmt, count=written.count, sha256=file_sha256),
            chain=ChainPart(
                head=HeadRef(seq=head.seq, hash=head.hash.hex()),
                first=written.first,
                last=written.last,
                hashes_sha256=written.digest.hexdigest(),
            ),
            key=KeyPart(id=key.id, algorithm="ed25519", fingerprint=export_key.fingerprint(key.public_key)),
        )
        raw = manifest_bytes(m)
        try:
            key_id, signature = await door().sign_export(raw)
        except VaultError:
            raise HTTPException(503, "signing_unavailable") from None
        if key_id != key.id or not _holds(key.public_key, signature, raw):
            raise HTTPException(503, "signing_unavailable")
        name = package_name(m.export_id, now)
        await asyncio.to_thread(_zip, folder / name, events_path, events_file, raw, signature,
                                export_key.public_pem(key.public_key), readme(events_file))
        detail = {
            "format": fmt,
            "filters": {k: v for k, v in filters.items() if k != "q"},
            "q": masked_q,
            "events": written.count,
            "sha256": file_sha256,
            "first_seq": written.first.seq if written.first else None,
            "last_seq": written.last.seq if written.last else None,
            "head_seq": head.seq,
            "key_id": str(key.id),
        }
        try:
            await record(
                db,
                Event(
                    action=AUDIT_EXPORTED,
                    actor=actor_of(user),
                    target=Target(type="audit_export", id=str(m.export_id)),
                    reason=reason,
                    source=source_of(request, auth_method="password", mfa=True),
                    result_detail=detail,
                ),
            )
        except AuditChainBusy as exc:
            raise HTTPException(503, "audit_busy") from exc
        # A failed commit means no answer is sent, so the folder goes with the rollback.
        event.listen(db.sync_session, "after_soft_rollback",
                     lambda *_: shutil.rmtree(folder, ignore_errors=True), once=True)
        return Package(folder=folder, path=folder / name, name=name)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


async def _write_events(
    db: AsyncSession, access: Access, f: reading.Filters, up_to: int, now: datetime, fmt: str, path: Path,
    max_bytes: int,
) -> _Written:
    """Writes the events file batch by batch, oldest first. A file over max_bytes: 422 export_too_large."""
    written = _Written()
    with path.open("wb") as file:
        if fmt == "csv":
            file.write(_csv_text([export_format.csv_header()]))
        async for batch in reading.ascending(db, access, f, up_to, now=now):
            if fmt == "csv":
                file.write(_csv_text([export_format.csv_row(e) for e in batch]))
            else:
                file.write(b"".join(export_format.json_line(e) for e in batch))
            for e in batch:
                written.digest.update(e.hash)
            written.count += len(batch)
            if written.first is None:
                written.first = Ref(seq=batch[0].seq, hash=batch[0].hash.hex())
            written.last = Ref(seq=batch[-1].seq, hash=batch[-1].hash.hex())
            if file.tell() > max_bytes:
                raise HTTPException(422, "export_too_large")
    return written


def _csv_text(rows: list[list[str]]) -> bytes:
    text = io.StringIO(newline="")
    csv.writer(text, lineterminator="\n").writerows(rows)
    return text.getvalue().encode()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _holds(public_raw: bytes, signature: bytes, data: bytes) -> bool:
    """Whether the signature of data checks with the public key."""
    try:
        Ed25519PublicKey.from_public_bytes(public_raw).verify(signature, data)
    except InvalidSignature:
        return False
    return True


def _zip(path: Path, events_path: Path, events_file: str, manifest_raw: bytes, signature: bytes, pem: str,
         readme_text: str) -> None:
    """Writes the package, its members in the order a person reads them."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.write(events_path, events_file)
        package.writestr("manifest.json", manifest_raw)
        package.writestr("manifest.sig", signature)
        package.writestr("public-key.pem", pem)
        package.writestr("README.txt", readme_text)
