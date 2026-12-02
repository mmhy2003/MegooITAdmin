"""The audit events of a terminal's file actions, and a session's file, drive and clipboard events read back from
audit_log. Each event
holds the account, the path, the kind, the size and the SHA-256; a failure holds its reason and no hash when none was
computed. File contents never enter an event."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import AuditEvent, Event, Result, Source
from app.auth.models import User
from app.auth.service import actor_of
from app.remote import sessions
from app.remote.actions import SESSION_ACTIONS_LISTED
from app.remote.live import LiveSession


def file_event(
    action: str,
    live: LiveSession,
    user: User,
    source: Source,
    *,
    path: str,
    kind: str | None,
    size: int | None,
    sha256: str | None,
    failure: str | None = None,
    extra: dict | None = None,
) -> Event:
    """One sftp.* event of the session, by its person: a failure when `failure` names the reason."""
    detail = {"account": live.account, "path": path, "kind": kind, "size": size, "sha256": sha256} | (extra or {})
    if failure:
        detail["reason"] = failure
    return sessions.session_event(
        action,
        live.facts,
        actor_of(user),
        source=source,
        detail=detail,
        result=Result.FAILURE if failure else Result.SUCCESS,
    )


async def file_actions(
    db: AsyncSession, session_id: UUID, since: datetime, limit: int = 500
) -> tuple[list[AuditEvent], bool]:
    """The session's file, drive and clipboard events from `since` on, oldest first, at most `limit`, and whether more
    were left out."""
    query = (
        select(AuditEvent)
        .where(
            AuditEvent.action.in_(SESSION_ACTIONS_LISTED),
            AuditEvent.context["remote_session"].astext == str(session_id),
            AuditEvent.time >= since,
        )
        .order_by(AuditEvent.seq)
        .limit(limit + 1)
    )
    rows = list((await db.scalars(query)).all())
    return rows[:limit], len(rows) > limit
