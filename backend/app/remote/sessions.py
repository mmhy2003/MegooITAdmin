"""The rows of remote sessions, terminals (ssh) and desktops (rdp, vnc), and their audit events. A row is inserted with
its remote_session.opened event, and closed with its remote_session.closed event, each in one transaction, so no session
goes unrecorded. Rows a stopped backend left open are closed at start-up. Each row holds its recording's key, sealed to
the vault: only the executor opens it, for a replay."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update

from app.audit import Actor, Event, Result, Source, Target, record
from app.auth.models import User
from app.auth.service import actor_of
from app.core.db import SessionLocal
from app.inventory.models import Server
from app.remote.actions import REMOTE_SESSION_CLOSED, REMOTE_SESSION_OPENED
from app.remote.models import RecordingChunk, RemoteSession
from app.remote.recording_crypto import new_key
from app.vault import keys
from app.vault.door import VaultUnavailable
from app.vault.sealing import seal_value

MAX_OPEN = 10
SYSTEM = Actor.system("backend")
BACKEND_RESTARTED = "backend_restarted"


@dataclass(frozen=True)
class Opened:
    """An open session, as its close needs it: the server's name and group are those at open."""

    id: UUID
    server_id: UUID | None
    server_name: str
    group_id: UUID
    started_at: datetime
    protocol: str = "ssh"
    # The recording's plain key; None for a session closed at start-up, which records nothing more.
    key: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SessionFacts:
    """Who opened a session and where, for the events of watching, replaying and ending it."""

    id: UUID
    server_id: UUID | None
    server_name: str
    group_id: UUID
    user_id: UUID
    user_name: str
    protocol: str = "ssh"


def _detail(server: Server, account: str, protocol: str, port: int | None) -> dict:
    """The connection an opened event names: `port` is the one connected to, None for the server's own."""
    port = server.port if port is None else port
    return {"account": account, "address": server.address, "port": port, "protocol": protocol}


def _target(server_id: UUID | None, server_name: str) -> Target:
    return Target(type="server", id=None if server_id is None else str(server_id), name=server_name)


def attempt_event(
    server: Server,
    user: User,
    *,
    account: str,
    reason: str | None,
    source: Source | None,
    refusal: str,
    protocol: str = "ssh",
    port: int | None = None,
) -> Event:
    """The remote_session.opened failure of an attempt that opened no shell; the caller records it alone."""
    return Event(
        action=REMOTE_SESSION_OPENED,
        actor=actor_of(user),
        result=Result.FAILURE,
        target=_target(server.id, server.name),
        context={"server_group_id": str(server.server_group_id)},
        source=source,
        reason=reason,
        result_detail={"reason": refusal} | _detail(server, account, protocol, port),
    )


def session_event(
    action: str,
    facts: SessionFacts,
    actor: Actor,
    *,
    source: Source | None,
    reason: str | None = None,
    detail: dict | None = None,
    result: Result = Result.SUCCESS,
) -> Event:
    """An event about the session, by `actor`: its server is the target, and its person is in the detail."""
    return Event(
        action=action,
        actor=actor,
        result=result,
        target=_target(facts.server_id, facts.server_name),
        context={"server_group_id": str(facts.group_id), "remote_session": str(facts.id)},
        source=source,
        reason=reason,
        result_detail={"user_id": str(facts.user_id), "user_name": facts.user_name, "protocol": facts.protocol}
        | (detail or {}),
    )


async def open_count(user_id: UUID) -> int:
    """The person's sessions still open, counted against MAX_OPEN."""
    async with SessionLocal() as db:
        query = select(func.count()).where(RemoteSession.user_id == user_id, RemoteSession.ended_at.is_(None))
        return await db.scalar(query)


async def open_session(
    server: Server,
    user: User,
    *,
    account: str,
    reason: str | None,
    source: Source | None,
    protocol: str = "ssh",
    port: int | None = None,
) -> Opened:
    """Inserts the row of a shell or desktop that opened, with a new recording key sealed to the vault, and records
    remote_session.opened, in one transaction. `port` is the one connected to, None for the server's own. No master key
    registered raises VaultUnavailable, and nothing is stored."""
    session_id, key = uuid.uuid4(), new_key()
    async with SessionLocal() as db:
        try:
            sealed = await seal_value(db, "recording-key", session_id, key)
        except keys.NoMasterKey:
            raise VaultUnavailable("no master key is registered: the recording's key cannot be sealed") from None
        row = RemoteSession(
            id=session_id,
            user_id=user.id,
            server_id=server.id,
            server_name=server.name,
            server_group_id=server.server_group_id,
            account=account,
            protocol=protocol,
            reason=reason,
            source_ip=source.ip if source else None,
            recording_key=sealed,
        )
        db.add(row)
        await db.flush()
        await db.refresh(row)
        event = Event(
            action=REMOTE_SESSION_OPENED,
            actor=actor_of(user),
            target=_target(server.id, server.name),
            context={"server_group_id": str(server.server_group_id), "remote_session": str(row.id)},
            source=source,
            reason=reason,
            result_detail=_detail(server, account, protocol, port),
        )
        # record() last: it holds the audit chain lock until the commit.
        await record(db, event)
        await db.commit()
        return Opened(row.id, server.id, server.name, server.server_group_id, row.started_at, protocol, key=key)


def _closed_event(
    opened: Opened,
    *,
    end_reason: str,
    exit_status: int | None,
    seconds: int,
    actor: Actor,
    source: Source | None,
    recording_bytes: int | None,
    ended_by_name: str | None = None,
    end_note: str | None = None,
) -> Event:
    detail = {
        "reason": end_reason,
        "duration_seconds": seconds,
        "exit_status": exit_status,
        "recording_bytes": recording_bytes,
        "protocol": opened.protocol,
    }
    if ended_by_name is not None:
        detail |= {"ended_by": ended_by_name, "note": end_note}
    return Event(
        action=REMOTE_SESSION_CLOSED,
        actor=actor,
        target=_target(opened.server_id, opened.server_name),
        context={"server_group_id": str(opened.group_id), "remote_session": str(opened.id)},
        source=source,
        result_detail=detail,
    )


def _seconds(started_at: datetime, ended_at: datetime) -> int:
    return int((ended_at - started_at).total_seconds())


async def close_session(
    opened: Opened,
    *,
    end_reason: str,
    exit_status: int | None,
    actor: Actor,
    source: Source | None,
    recording_bytes: int | None = None,
    ended_by_name: str | None = None,
    end_note: str | None = None,
) -> int:
    """Closes the row and records remote_session.closed, in one transaction. Returns how long it was open, in whole
    seconds. A row closed already records nothing and returns 0. `ended_by_name` and `end_note` are the Owner who
    ended the session and what they wrote."""
    async with SessionLocal() as db:
        closed = (
            await db.execute(
                update(RemoteSession)
                .where(RemoteSession.id == opened.id, RemoteSession.ended_at.is_(None))
                .values(
                    ended_at=func.now(),
                    end_reason=end_reason,
                    exit_status=exit_status,
                    recording_bytes=recording_bytes,
                    ended_by_name=ended_by_name,
                    end_note=end_note,
                )
                .returning(RemoteSession.started_at, RemoteSession.ended_at)
            )
        ).first()
        if closed is None:
            return 0
        seconds = _seconds(closed.started_at, closed.ended_at)
        event = _closed_event(
            opened,
            end_reason=end_reason,
            exit_status=exit_status,
            seconds=seconds,
            actor=actor,
            source=source,
            recording_bytes=recording_bytes,
            ended_by_name=ended_by_name,
            end_note=end_note,
        )
        # record() last: it holds the audit chain lock until the commit.
        await record(db, event)
        await db.commit()
        return seconds


async def close_stale() -> int:
    """Closes every row still open, as a backend that starts holds no shell or desktop, with backend_restarted by
    SYSTEM, and sets its recording_bytes to the size of the pieces it stored. Returns how many it closed."""
    stored = (
        select(func.coalesce(func.sum(func.octet_length(RecordingChunk.data)), 0))
        .where(RecordingChunk.session_id == RemoteSession.id)
        .scalar_subquery()
    )
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                update(RemoteSession)
                .where(RemoteSession.ended_at.is_(None))
                .values(ended_at=func.now(), end_reason=BACKEND_RESTARTED, recording_bytes=stored)
                .returning(
                    RemoteSession.id,
                    RemoteSession.server_id,
                    RemoteSession.server_name,
                    RemoteSession.server_group_id,
                    RemoteSession.started_at,
                    RemoteSession.ended_at,
                    RemoteSession.recording_bytes,
                    RemoteSession.protocol,
                )
            )
        ).all()
        for row in rows:
            opened = Opened(row.id, row.server_id, row.server_name, row.server_group_id, row.started_at, row.protocol)
            seconds = _seconds(row.started_at, row.ended_at)
            event = _closed_event(
                opened,
                end_reason=BACKEND_RESTARTED,
                exit_status=None,
                seconds=seconds,
                actor=SYSTEM,
                source=None,
                recording_bytes=row.recording_bytes,
            )
            # record() last: it holds the audit chain lock until the commit.
            await record(db, event)
        await db.commit()
        return len(rows)
