"""The audit export signing key: one Ed25519 key, its raw private bytes sealed in audit_export_keys to the row's own
ID. The executor makes it at its first start and alone opens it, to sign a manifest; the API reads only the public
half. Keys are never deleted, so an old export still verifies; the newest row is the active key. Nothing here logs or
raises with key material."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import manifest, record
from app.executor import audit
from app.vault import crypto, sealing
from app.vault.crypto import MasterKey
from app.vault.models import AuditExportKey
from app.vault.platform_key import Outcome

PURPOSE = "audit-export-key"
ALGORITHM = "ed25519"

fingerprint = manifest.fingerprint


@dataclass(frozen=True)
class ActiveKey:
    """The active key's public half, as the API reads it."""

    id: uuid.UUID
    public_key: bytes
    created_at: datetime


def public_pem(public_raw: bytes) -> str:
    """The public key as SubjectPublicKeyInfo PEM text, which openssl reads."""
    public = Ed25519PublicKey.from_public_bytes(public_raw)
    return public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


async def store(session: AsyncSession, private: Ed25519PrivateKey) -> uuid.UUID:
    """Seals the raw private key to the row's own ID and adds the row. Flushes; never records and never commits."""
    row_id = uuid.uuid4()
    raw = private.private_bytes_raw()
    sealed = await sealing.seal_value(session, PURPOSE, row_id, raw)
    session.add(AuditExportKey(id=row_id, public_key=private.public_key().public_bytes_raw(), sealed=sealed))
    await session.flush()
    return row_id


async def ensure(sessions: async_sessionmaker[AsyncSession]) -> tuple[Outcome, str]:
    """Makes the signing key at the executor's first start, or finds one stored. Returns the outcome and the active
    key's fingerprint."""
    async with sessions() as session:
        row = await active(session)
    if row is not None:
        return Outcome.PRESENT, fingerprint(row.public_key)
    private = Ed25519PrivateKey.generate()
    fp = fingerprint(private.public_key().public_bytes_raw())
    async with sessions() as session:
        row_id = await store(session, private)
        # record() last: it holds the audit chain lock until the commit.
        await record(session, audit.export_key_created(row_id, fp))
        await session.commit()
    return Outcome.CREATED, fp


async def active(session: AsyncSession) -> AuditExportKey | None:
    """The executor's read: the whole newest row, its sealed half included."""
    query = select(AuditExportKey).order_by(AuditExportKey.created_at.desc(), AuditExportKey.id.desc()).limit(1)
    return (await session.execute(query)).scalar_one_or_none()


async def active_public(session: AsyncSession) -> ActiveKey | None:
    """The API's read of the active key: only the columns its role may select."""
    query = (
        select(AuditExportKey.id, AuditExportKey.public_key, AuditExportKey.created_at)
        .order_by(AuditExportKey.created_at.desc(), AuditExportKey.id.desc())
        .limit(1)
    )
    found = (await session.execute(query)).one_or_none()
    return None if found is None else ActiveKey(found.id, found.public_key, found.created_at)


async def public_keys(session: AsyncSession) -> dict[uuid.UUID, bytes]:
    """Every key's raw public half by its ID, so an export signed by an older key still verifies."""
    rows = await session.execute(select(AuditExportKey.id, AuditExportKey.public_key))
    return {row.id: row.public_key for row in rows}


def sign(row: AuditExportKey, master_key: MasterKey, data: bytes) -> bytes:
    """Opens the row's private key and signs `data` with it: 64 bytes."""
    raw = crypto.open_blob(master_key, PURPOSE, str(row.id), row.sealed)
    return Ed25519PrivateKey.from_private_bytes(raw).sign(data)
