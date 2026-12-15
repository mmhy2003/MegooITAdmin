"""Searches of the audit log are themselves audited: one audit.searched event per person and search, however
many pages of it they read. Valkey remembers the searches recorded in the last KEY_SECONDS."""

import asyncio
import hashlib
import json
from typing import Literal

from fastapi import HTTPException, Request
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from valkey.exceptions import ValkeyError

from app.audit.actions import AUDIT_SEARCHED
from app.audit.writer import AuditChainBusy, record
from app.auth.models import User
from app.auth.service import actor_of, auth_event
from app.core.valkey import valkey_client
from app.vault import secret_scan

KEY_SECONDS = 600
CURSOR_KEYS = ("before", "page", "q")  # paging through a search, or its text, which goes in apart
RELATIVE_RANGES = ("1h", "7d")  # their since and until move with the clock, so they are not part of the search

SearchKind = Literal["events", "approvals", "chain", "agent_sessions", "remote_sessions"]


def fingerprint(kind: str, filters: dict, masked_q: str | None) -> str:
    """The SHA-256 of the search, whatever the order of its filters."""
    canonical = json.dumps({"kind": kind, "filters": filters, "q": masked_q}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def record_search(
    db: AsyncSession, request: Request, user: User, kind: SearchKind, filters: dict, q: str | None, rows: int
) -> None:
    """Records audit.searched in `db`'s transaction unless this person recorded the same search in the last
    KEY_SECONDS. Without Valkey, every read is recorded. A busy audit chain answers 503 audit_busy."""
    filters = {key: value for key, value in filters.items() if key not in CURSOR_KEYS}
    if filters.get("range") in RELATIVE_RANGES:
        filters.pop("since", None)
        filters.pop("until", None)
    masked_q = secret_scan.mask(q)[0] if q else q
    fp = fingerprint(kind, filters, masked_q)
    key = f"audit:searched:{user.id}:{fp}"

    previous, stored = None, False
    client = valkey_client()
    try:
        previous = await client.set(key, "1", ex=KEY_SECONDS, get=True)
        stored = True
    except (ValkeyError, OSError):  # TimeoutError is an OSError
        pass
    finally:
        await client.aclose()
    if previous is not None:
        return  # a repeat: the SET renewed the key

    detail = {"kind": kind, "filters": filters, "q": masked_q, "rows": rows, "fingerprint": fp}
    try:
        await record(db, auth_event(request, AUDIT_SEARCHED, actor_of(user), mfa=True, detail=detail))
    except BaseException as exc:
        if stored:
            await _forget(key)
        if isinstance(exc, AuditChainBusy):
            raise HTTPException(503, "audit_busy") from exc
        raise
    if stored:
        # The event is stored only once db commits: a rollback instead (a failed commit) forgets the search too.
        event.listen(db.sync_session, "after_soft_rollback", lambda *_: _forget_soon(key), once=True)


_forgetting: set[asyncio.Task] = set()


def _forget_soon(key: str) -> None:
    """Forgets the key from the session's synchronous rollback hook, on the running loop."""
    task = asyncio.get_running_loop().create_task(_forget(key))
    _forgetting.add(task)
    task.add_done_callback(_forgetting.discard)


async def forgotten() -> None:
    """Waits until the keys of rolled back searches are forgotten."""
    while _forgetting:
        await asyncio.gather(*_forgetting)


async def _forget(key: str) -> None:
    """Deletes the key, so the next read of the search records it. Best effort: the key expires anyway."""
    client = valkey_client()
    try:
        await client.delete(key)
    except (ValkeyError, OSError):
        pass
    finally:
        await client.aclose()
