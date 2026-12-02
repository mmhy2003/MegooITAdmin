"""The remote sessions as the Audit page reads them: the list, newest first and filtered, one session, and the
facts of one for the events of replaying and ending it. Each answer says what became of its recording."""

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.inventory.models import ServerGroup
from app.remote.models import RemoteSession
from app.remote.schemas import RecordingState, RemoteSessionList, RemoteSessionOut, RemoteSessionPerson
from app.remote.sessions import SessionFacts

PAGE_SIZE = 50
# The retention of a session whose group was removed since.
DEFAULT_DAYS = 90


def recording_state(row: RemoteSession) -> RecordingState:
    if row.ended_at is None:
        return "live"
    if row.recording_deleted_at is not None:
        return "deleted"
    if row.recording_key is None:
        return "not_recorded"
    return "available"


def _out(row: RemoteSession, user_name: str, group_name: str | None, days: int | None) -> RemoteSessionOut:
    state = recording_state(row)
    until = None
    if state == "available":
        until = (row.ended_at + timedelta(days=days if days is not None else DEFAULT_DAYS)).date()
    return RemoteSessionOut(
        id=row.id,
        protocol=row.protocol,
        user_id=row.user_id,
        user_name=user_name,
        server_id=row.server_id,
        server_name=row.server_name,
        server_group_id=row.server_group_id,
        group_name=group_name,
        account=row.account,
        reason=row.reason,
        source_ip=row.source_ip,
        started_at=row.started_at,
        ended_at=row.ended_at,
        end_reason=row.end_reason,
        exit_status=row.exit_status,
        ended_by_name=row.ended_by_name,
        end_note=row.end_note,
        recording_state=state,
        recording_bytes=row.recording_bytes,
        recording_until=until,
    )


def _query() -> Select:
    """Each session with its person's name, and its group's name and days while the group exists."""
    return (
        select(RemoteSession, User.name, ServerGroup.name, ServerGroup.session_recording_days)
        .join(User, User.id == RemoteSession.user_id)
        .outerjoin(ServerGroup, ServerGroup.id == RemoteSession.server_group_id)
    )


async def list_sessions(
    db: AsyncSession,
    *,
    state: Literal["live", "ended"] | None,
    type: Literal["terminal", "desktop"] | None,
    person: UUID | None,
    server: str | None,
    since: datetime | None,
    page: int,
) -> RemoteSessionList:
    """One page of the sessions, newest first, with the people and the server names of every session for the
    filters. A terminal is an ssh session, a desktop an rdp or vnc one."""
    query = _query()
    if state == "live":
        query = query.where(RemoteSession.ended_at.is_(None))
    elif state == "ended":
        query = query.where(RemoteSession.ended_at.is_not(None))
    if type == "terminal":
        query = query.where(RemoteSession.protocol == "ssh")
    elif type == "desktop":
        query = query.where(RemoteSession.protocol.in_(("rdp", "vnc")))
    if person is not None:
        query = query.where(RemoteSession.user_id == person)
    if server is not None:
        query = query.where(RemoteSession.server_name == server)
    if since is not None:
        query = query.where(RemoteSession.started_at >= since)
    query = (
        query.order_by(RemoteSession.started_at.desc(), RemoteSession.id.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE + 1)
    )
    rows = (await db.execute(query)).all()
    people = await db.execute(
        select(User.id, User.name)
        .where(User.id.in_(select(RemoteSession.user_id)))
        .order_by(User.name, User.id)
    )
    servers = await db.scalars(select(RemoteSession.server_name).distinct().order_by(RemoteSession.server_name))
    return RemoteSessionList(
        items=[_out(*row) for row in rows[:PAGE_SIZE]],
        has_more=len(rows) > PAGE_SIZE,
        people=[RemoteSessionPerson(id=id, name=name) for id, name in people],
        servers=list(servers),
    )


async def one_session(db: AsyncSession, session_id: UUID) -> RemoteSessionOut | None:
    row = (await db.execute(_query().where(RemoteSession.id == session_id))).first()
    return None if row is None else _out(*row)


async def facts_of(db: AsyncSession, session_id: UUID) -> tuple[RemoteSession, SessionFacts] | None:
    """The session's row and who opened it where, or None for an unknown id."""
    found = (
        await db.execute(
            select(RemoteSession, User.name)
            .join(User, User.id == RemoteSession.user_id)
            .where(RemoteSession.id == session_id)
        )
    ).first()
    if found is None:
        return None
    row, user_name = found
    facts = SessionFacts(
        id=row.id,
        server_id=row.server_id,
        server_name=row.server_name,
        group_id=row.server_group_id,
        user_id=row.user_id,
        user_name=user_name,
        protocol=row.protocol,
    )
    return row, facts
