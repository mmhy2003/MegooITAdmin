"""Audit exports: a package of the events a search finds, signed by the executor, and the check of one uploaded.

A package is built whole in a temporary folder before anything is sent: the manifest needs the finished events file's
hash, and audit.exported is recorded and committed before the answer goes out.
"""

import asyncio
import csv
import hashlib
import io
import lzma
import shutil
import tempfile
import zipfile
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException, Request
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.audit import export_format, manifest, reading
from app.audit.actions import AUDIT_EXPORT_VERIFIED, AUDIT_EXPORTED
from app.audit.chain import time_text
from app.audit.events import Event, Result, Target
from app.audit.http import source_of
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
    manifest_bytes,
    package_name,
    readme,
)
from app.audit.models import AuditChainHead
from app.audit.schemas import CheckOut, ExportIn, ManifestOut, VerifyOut
from app.audit.writer import AuditChainBusy, record, record_alone
from app.auth.models import User
from app.auth.service import actor_of
from app.core.config import get_settings
from app.vault import export_key, secret_scan
from app.vault.crypto import VaultError
from app.vault.door import door

CHUNK = 1024 * 1024
# An Ed25519 signature is 64 bytes; more than this is not read.
MAX_SIGNATURE = 1024
# What a damaged or hostile zip raises while its members are read.
_ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, NotImplementedError, RuntimeError, OSError)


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


class NotAnExport(Exception):
    """An upload that is not a package of this format; export_id when its manifest could be read."""

    def __init__(self, export_id: UUID | None = None) -> None:
        super().__init__(export_id)
        self.export_id = export_id


class _TooLarge(Exception):
    """An upload whose body passed the size limit while it was read."""


@dataclass(frozen=True)
class _Read:
    """What an uploaded package holds: the manifest and its exact bytes, the signature, the events file's SHA-256, and
    its rows, None when they cannot be read."""

    manifest: Manifest
    manifest_raw: bytes
    signature: bytes
    file_sha256: str
    rows: list[tuple[int, bytes]] | None


async def verify(db: AsyncSession, request: Request, user: User) -> VerifyOut:
    """Checks the uploaded package against its manifest and records audit.export_verified, success only when all five
    checks pass. A body over the size limit: 413 package_too_large, recorded nowhere. An upload that is not a package:
    422 not_an_export, recorded as a failure in its own transaction. The package's own public-key.pem is never read:
    the signature is checked with the keys the platform stores."""
    limit = get_settings().audit_export_max_bytes()
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "package_too_large")
    # The sign-in lookup may have moved last_seen_at: commit it, so the body's stream holds no row lock.
    await db.commit()
    folder = Path(tempfile.mkdtemp(prefix="audit-verify-"))
    try:
        try:
            await _receive(request, folder / "package.zip", limit)
        except _TooLarge:
            raise HTTPException(413, "package_too_large") from None
        try:
            read = await asyncio.to_thread(_read_package, folder, limit)
        except NotAnExport as refused:
            await record_alone(_verified_event(request, user, refused.export_id, Result.FAILURE,
                                               {"refused": "not_an_export"}))
            raise HTTPException(422, "not_an_export") from None
        keys = await export_key.public_keys(db)
        checks = manifest.check(read.manifest, read.manifest_raw, read.signature, keys, read.file_sha256, read.rows)
        ok = all(c.ok for c in checks)
        detail = {"checks": {c.name: c.ok for c in checks}, "key_id": str(read.manifest.key.id)}
        try:
            await record(db, _verified_event(request, user, read.manifest.export_id,
                                             Result.SUCCESS if ok else Result.FAILURE, detail))
        except AuditChainBusy as exc:
            raise HTTPException(503, "audit_busy") from exc
        return VerifyOut(ok=ok, checks=[CheckOut(**asdict(c)) for c in checks],
                         manifest=ManifestOut.model_validate(read.manifest.model_dump(mode="json")))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def _receive(request: Request, path: Path, limit: int) -> None:
    """Writes the request's body to path. Past limit bytes, whatever Content-Length said: _TooLarge."""
    size = 0
    with path.open("wb") as file:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise _TooLarge()
            if chunk:
                await asyncio.to_thread(file.write, chunk)


def _read_package(folder: Path, limit: int) -> _Read:
    """Reads the manifest, the signature and the events file the manifest names from folder/package.zip. Anything
    that is not such a package, or an events file whose real size passes limit: NotAnExport."""
    try:
        package = zipfile.ZipFile(folder / "package.zip")
    except _ZIP_ERRORS:
        raise NotAnExport() from None
    with package:
        names = set(package.namelist())
        if not {"manifest.json", "manifest.sig"} <= names:
            raise NotAnExport()
        manifest_raw = _member(package, "manifest.json", MAX_MANIFEST + 1, None)
        try:
            m = manifest.parse(manifest_raw)
        except NotAManifest:
            raise NotAnExport() from None
        signature = _member(package, "manifest.sig", MAX_SIGNATURE, m.export_id)
        if m.events.file not in names:
            raise NotAnExport(m.export_id)
        events_path = folder / "events"
        file_sha256 = _copy_events(package, m.events.file, events_path, limit, m.export_id)
    with events_path.open("rb") as file:
        try:
            rows = export_format.read_rows(m.events.format, file)
        except export_format.Unreadable:
            rows = None
    return _Read(manifest=m, manifest_raw=manifest_raw, signature=signature, file_sha256=file_sha256, rows=rows)


def _member(package: zipfile.ZipFile, name: str, most: int, export_id: UUID | None) -> bytes:
    """At most `most` bytes of the member."""
    try:
        with package.open(name) as member:
            return member.read(most)
    except _ZIP_ERRORS:
        raise NotAnExport(export_id) from None


def _copy_events(package: zipfile.ZipFile, name: str, path: Path, limit: int, export_id: UUID) -> str:
    """Copies the events member to path in chunks and answers its SHA-256. The bytes are counted as they come, so a
    member that declares a small size and holds more is still stopped past limit."""
    digest = hashlib.sha256()
    size = 0
    with path.open("wb") as file:
        try:
            member = package.open(name)
        except _ZIP_ERRORS:
            raise NotAnExport(export_id) from None
        with member:
            while True:
                try:
                    chunk = member.read(CHUNK)
                except _ZIP_ERRORS:
                    raise NotAnExport(export_id) from None
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise NotAnExport(export_id)
                digest.update(chunk)
                file.write(chunk)
    return digest.hexdigest()


def _verified_event(request: Request, user: User, export_id: UUID | None, result: Result,
                    detail: dict[str, Any]) -> Event:
    return Event(
        action=AUDIT_EXPORT_VERIFIED,
        actor=actor_of(user),
        target=Target(type="audit_export", id=str(export_id)) if export_id else None,
        result=result,
        result_detail=detail,
        source=source_of(request, auth_method="password", mfa=True),
    )
