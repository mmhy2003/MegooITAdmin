"""The decision model's settings the Owner reads, changes and tests, between the routes and the table. The model key
is vault-held and never leaves: only the executor's vault door opens it, for a Test; answers say only whether a key is
saved, and events say only whether it was kept, replaced or removed."""

import time
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import Result, Target, changes, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.decision import actions, client
from app.decision.models import DecisionModelSettings
from app.decision.question import SAMPLE_COMMAND
from app.decision.schemas import DecisionModelIn, DecisionModelOut, DecisionTestOut
from app.gateway.classifier import Silent
from app.vault import keys
from app.vault.crypto import VaultError
from app.vault.door import door
from app.vault.sealing import DECISION_MODEL_ROW, seal_value

FIELDS = ("enabled", "model", "api_base")
TARGET = Target(type="decision_model", id="1", name="Decision model")


async def _seal(db: AsyncSession, plain: str) -> bytes:
    """The key sealed to the vault for the row. No master key registered: 503 vault_not_ready."""
    try:
        return await seal_value(db, "model-key", DECISION_MODEL_ROW, plain.encode())
    except keys.NoMasterKey:
        raise HTTPException(503, "vault_not_ready") from None


async def _row(db: AsyncSession, *, for_update: bool = False) -> DecisionModelSettings:
    query = select(DecisionModelSettings).where(DecisionModelSettings.id == 1)
    return (await db.scalars(query.with_for_update() if for_update else query)).one()


def _out(row: DecisionModelSettings) -> DecisionModelOut:
    return DecisionModelOut(
        **{field: getattr(row, field) for field in FIELDS},
        key_set=row.api_key is not None,
        key_changed_at=row.key_changed_at,
        updated_at=row.updated_at,
    )


def _audited(row: DecisionModelSettings) -> dict[str, Any]:
    return {field: getattr(row, field) for field in FIELDS}


async def get_settings(db: AsyncSession) -> DecisionModelOut:
    return _out(await _row(db))


async def put_settings(db: AsyncSession, request: Request, owner: User, body: DecisionModelIn) -> DecisionModelOut:
    row = await _row(db, for_update=True)
    before = _audited(row)
    for field in FIELDS:
        setattr(row, field, getattr(body, field))
    if body.api_key == "":
        row.api_key, row.key_changed_at, key = None, None, "removed"
    elif body.api_key is not None:
        row.api_key, row.key_changed_at, key = await _seal(db, body.api_key), func.now(), "replaced"
    else:
        key = "kept"
    change = changes(before, _audited(row))
    row.updated_at = func.now()
    await db.flush()
    await db.refresh(row)
    out = _out(row)
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.DECISION_MODEL_CHANGED,
            actor_of(owner),
            mfa=True,
            target=TARGET,
            change=change,
            detail={"key": key},
        ),
    )
    return out


async def test_model(db: AsyncSession, request: Request, owner: User) -> DecisionTestOut:
    """Asks the model about the sample command, switched on or not. A silent model is an answer too, and is
    recorded."""
    row = await _row(db)
    if row.model is None:
        raise HTTPException(409, "decision_model_not_set_up")
    started = time.monotonic()
    try:
        key = None if row.api_key is None else (await door().model_key()).reveal().decode()
        answer = await client.ask(row.model, row.api_base, key, SAMPLE_COMMAND, client.TEST_TIMEOUT_SECONDS)
    except VaultError:
        answer, reason = None, "vault_unavailable"
    except Silent as silent:
        answer, reason = None, silent.reason
    else:
        reason = None
    ms = int((time.monotonic() - started) * 1000)
    if answer is None:
        out = DecisionTestOut(ok=False, ms=ms, model=None, probabilities=None, steering=None, reason=reason)
    else:
        out = DecisionTestOut(
            ok=True,
            ms=ms,
            model=answer.model,
            probabilities=answer.probabilities,
            steering=answer.steering,
            reason=None,
        )
    await record(
        db,
        auth_event(
            request,
            actions.DECISION_MODEL_TESTED,
            actor_of(owner),
            mfa=True,
            target=TARGET,
            result=Result.SUCCESS if out.ok else Result.FAILURE,
            detail={"ok": out.ok, "reason": out.reason, "ms": out.ms},
        ),
    )
    return out
