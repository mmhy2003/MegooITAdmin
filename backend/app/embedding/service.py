"""The embedding model's settings the Owner reads, changes and tests, between the routes and the table. The embedding
key is vault-held and never leaves: only the executor's vault door opens it, here for a Test; answers say only whether a
key is saved, and events say only whether it was kept, replaced or removed."""

import time
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import Result, Target, changes, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.embedding import actions, client
from app.embedding.client import EmbeddingFailed
from app.embedding.models import EmbeddingModelSettings
from app.embedding.schemas import EmbeddingModelIn, EmbeddingModelOut, EmbeddingTestOut
from app.kb.models import KbEntry, KbPassage
from app.kb.service import has_notes
from app.vault import keys
from app.vault.crypto import VaultError
from app.vault.door import door
from app.vault.sealing import EMBEDDING_MODEL_ROW, seal_value

FIELDS = ("enabled", "model", "api_base")
TARGET = Target(type="embedding_model", id="1", name="Embedding model")
SAMPLE_TEXT = "The disk of the web server is full."


async def _seal(db: AsyncSession, plain: str) -> bytes:
    """The key sealed to the vault for the row. No master key registered: 503 vault_not_ready."""
    try:
        return await seal_value(db, "embedding-key", EMBEDDING_MODEL_ROW, plain.encode())
    except keys.NoMasterKey:
        raise HTTPException(503, "vault_not_ready") from None


async def _row(db: AsyncSession, *, for_update: bool = False) -> EmbeddingModelSettings:
    query = select(EmbeddingModelSettings).where(EmbeddingModelSettings.id == 1)
    return (await db.scalars(query.with_for_update() if for_update else query)).one()


async def _ready(db: AsyncSession, generation: int) -> tuple[int, int]:
    """How many entries are ready, of how many: their current version has passages of this generation. An entry without
    a body has nothing to prepare and is not counted."""
    passages = exists().where(
        KbPassage.entry_id == KbEntry.id,
        KbPassage.version == KbEntry.current_version,
        KbPassage.generation == generation,
    )
    counted = select(func.count().filter(passages), func.count()).select_from(KbEntry).where(has_notes())
    ready, total = (await db.execute(counted)).one()
    return ready, total


async def _out(db: AsyncSession, row: EmbeddingModelSettings) -> EmbeddingModelOut:
    ready, total = await _ready(db, row.generation)
    return EmbeddingModelOut(
        **{field: getattr(row, field) for field in FIELDS},
        key_set=row.api_key is not None,
        key_changed_at=row.key_changed_at,
        updated_at=row.updated_at,
        ready=ready,
        total=total,
        last_failure=row.last_failure,
        last_failure_at=row.last_failure_at,
        retry_at=row.retry_at,
    )


def _audited(row: EmbeddingModelSettings) -> dict[str, Any]:
    return {field: getattr(row, field) for field in FIELDS}


async def get_settings(db: AsyncSession) -> EmbeddingModelOut:
    return await _out(db, await _row(db))


async def put_settings(db: AsyncSession, request: Request, owner: User, body: EmbeddingModelIn) -> EmbeddingModelOut:
    """Saves the settings. Another model or API base is a new generation, and the loop tries again at once."""
    row = await _row(db, for_update=True)
    before = _audited(row)
    if (body.model, body.api_base) != (row.model, row.api_base):
        row.generation += 1
    for field in FIELDS:
        setattr(row, field, getattr(body, field))
    if body.api_key == "":
        row.api_key, row.key_changed_at, key = None, None, "removed"
    elif body.api_key is not None:
        row.api_key, row.key_changed_at, key = await _seal(db, body.api_key), func.now(), "replaced"
    else:
        key = "kept"
    row.last_failure = row.last_failure_at = row.retry_at = None
    change = changes(before, _audited(row))
    row.updated_at = func.now()
    await db.flush()
    await db.refresh(row)
    out = await _out(db, row)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.EMBEDDING_MODEL_CHANGED,
            actor_of(owner),
            mfa=True,
            target=TARGET,
            change=change,
            detail={"key": key},
        ),
    )
    return out


async def test_model(db: AsyncSession, request: Request, owner: User) -> EmbeddingTestOut:
    """Embeds the sample text, whether the model is switched on or not. A failure is an answer too, and is
    recorded."""
    row = await _row(db)
    if row.model is None:
        raise HTTPException(409, "embedding_model_not_set_up")
    dimensions = reason = None
    started = time.monotonic()
    try:
        key = None if row.api_key is None else (await door().embedding_key()).reveal().decode()
        [numbers] = await client.embed(row.model, row.api_base, key, [SAMPLE_TEXT], client.TEST_TIMEOUT_SECONDS)
        dimensions = len(numbers)
    except VaultError:
        reason = "vault_unavailable"
    except EmbeddingFailed as failed:
        reason = failed.reason
    ms = int((time.monotonic() - started) * 1000)
    out = EmbeddingTestOut(ok=reason is None, ms=ms, dimensions=dimensions, reason=reason)
    await record(
        db,
        auth_event(
            request,
            actions.EMBEDDING_MODEL_TESTED,
            actor_of(owner),
            mfa=True,
            target=TARGET,
            result=Result.SUCCESS if out.ok else Result.FAILURE,
            detail={"ok": out.ok, "reason": out.reason, "ms": out.ms, "dimensions": out.dimensions},
        ),
    )
    return out
