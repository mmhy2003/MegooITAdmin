"""The routes of remote access: the Owner sets each group's policy, a person reads what a server's terminal needs, and
gives a group's second factor, an Owner or an Auditor lists the remote sessions, their file actions, and replays their
recordings, and an Owner ends a live one."""

import asyncio
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select

from app.access.deps import require_any_grant, require_grant, require_owner, require_owner_or_auditor
from app.access.permissions import Permission
from app.audit import AuditEvent, Result, Target, audited, changes, record, record_alone, source_of
from app.audit.searches import record_search
from app.auth import actions as auth_actions
from app.auth import clock
from app.auth.deps import CurrentSession, CurrentUser
from app.auth.router import refused
from app.auth.service import Refusal, actor_of, auth_event
from app.core.db import DbSession
from app.inventory import service as inventory_service
from app.inventory.deps import group_of_server
from app.inventory.models import Server, ServerGroup
from app.inventory.schemas import ServerGroupOut
from app.inventory.server_schemas import ConnectionSettings
from app.remote import actions, file_events, history, live, recording, sessions, verification
from app.remote.policy import SessionPolicy, allowed_at, apply_policy, hours_problem, local_time, policy_of
from app.remote.schemas import (
    FileActionList,
    FileActionOut,
    RemoteSessionList,
    RemoteSessionOut,
    SecondFactorIn,
    SecondFactorOut,
    TerminalAccessOut,
    TerminateIn,
    TerminateOut,
)
from app.vault.crypto import VaultError
from app.vault.door import OpeningNotFound, door, reason_of

router = APIRouter()

# How long the terminate route waits for the session's row to close.
TERMINATE_WAIT = 5.0


@router.get(
    "/servers/{server_id}/terminal-access",
    dependencies=[Depends(require_grant(Permission.CONNECT_SSH, group=group_of_server))],
)
async def read_terminal_access(server_id: UUID, db: DbSession, session: CurrentSession) -> TerminalAccessOut:
    """The accounts a terminal may sign in as and the group's policy, as it stands now for this browser. Not audited:
    it only reads. A Windows server: 409 not_an_ssh_server."""
    server = await db.get(Server, server_id)
    if server is None:  # removed since the guard looked
        raise HTTPException(404, "not_found")
    if server.os != "linux":
        raise HTTPException(409, "not_an_ssh_server")
    group = await db.get(ServerGroup, server.server_group_id)
    policy = policy_of(group)
    now = clock.now()
    return TerminalAccessOut(
        accounts=ConnectionSettings.model_validate(server.connection_settings).terminal_accounts,
        require_reason=policy.require_reason,
        require_second_factor=policy.require_second_factor,
        second_factor_fresh_until=await verification.fresh_until(db, session.id, group.id),
        hours=policy.hours,
        hours_allow_now=allowed_at(policy.hours, now),
        local_time=local_time(policy.hours, now) if policy.hours else None,
        idle_minutes=policy.idle_minutes,
    )


@router.put(
    "/server-groups/{group_id}/session-policy",
    dependencies=[Depends(require_owner), audited(actions.SERVER_GROUP_SESSION_POLICY_CHANGED)],
)
async def set_session_policy(
    group_id: UUID, body: SessionPolicy, request: Request, db: DbSession, user: CurrentUser
) -> ServerGroupOut:
    """Replaces the group's policy. Hours that cannot be used: 422 with the problem. Nothing differs: 409."""
    group = await db.scalar(select(ServerGroup).where(ServerGroup.id == group_id).with_for_update())
    if group is None:
        raise HTTPException(404, "not_found")
    if body.hours is not None and (problem := hours_problem(body.hours)) is not None:
        raise HTTPException(422, problem)
    old = policy_of(group)
    change = changes(old.model_dump(mode="json", by_alias=True), body.model_dump(mode="json", by_alias=True))
    if change is None:
        raise HTTPException(409, "no_change")
    apply_policy(group, body)
    await db.flush()
    # record() last: it holds the audit chain lock until the commit.
    await record(
        db,
        auth_event(
            request,
            actions.SERVER_GROUP_SESSION_POLICY_CHANGED,
            actor_of(user),
            mfa=True,
            target=Target(type="server_group", id=str(group.id), name=group.name),
            change=change,
        ),
    )
    return inventory_service._out(
        group,
        await inventory_service._member_count(db, group.id),
        await inventory_service._server_count(db, group.id),
        True,
    )


@router.post(
    "/server-groups/{group_id}/second-factor",
    response_model=SecondFactorOut,
    dependencies=[
        Depends(require_any_grant(Permission.CONNECT_SSH, Permission.CONNECT_RDP)),
        audited(auth_actions.MFA_USED, auth_actions.MFA_FAILED),
    ],
)
async def give_second_factor(
    group_id: UUID, body: SecondFactorIn, request: Request, db: DbSession, session: CurrentSession, user: CurrentUser
) -> SecondFactorOut | JSONResponse:
    """A current authenticator code opens the group's terminals and desktops to this browser for 10 minutes. A wrong
    code counts towards the account's lock: 401 wrong_code, locked or undecryptable. A vault door that does not
    answer: 503 vault_unavailable, not counted."""
    result = await verification.verify_code(db, request, user, session.id, group_id, body.code)
    if isinstance(result, Refusal):
        return refused(result)
    return SecondFactorOut(fresh_until=result)


@router.get("/remote-sessions", dependencies=[Depends(require_owner_or_auditor)])
async def list_remote_sessions(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    state: Literal["live", "ended"] | None = None,
    type: Literal["terminal", "desktop"] | None = None,
    person: UUID | None = None,
    server: str | None = Query(None, max_length=200),
    since: datetime | None = None,
    page: int = Query(1, ge=1),
) -> RemoteSessionList:
    """The remote sessions, newest first, 50 a page, of everyone on every server: terminals or desktops alone with
    `type`. Records audit.searched once per new search, whatever the page."""
    found = await history.list_sessions(
        db, state=state, type=type, person=person, server=server, since=since, page=page
    )
    filters = {"state": state, "type": type, "person": person, "server": server, "since": since}
    searched = {key: jsonable_encoder(value) for key, value in filters.items() if value is not None}
    await record_search(db, request, user, "remote_sessions", searched, None, len(found.items))
    return found


@router.get("/remote-sessions/{session_id}", dependencies=[Depends(require_owner_or_auditor)])
async def read_remote_session(session_id: UUID, db: DbSession) -> RemoteSessionOut:
    """One remote session, with its recording's state, size and last day. Not audited: it only reads."""
    found = await history.one_session(db, session_id)
    if found is None:
        raise HTTPException(404, "not_found")
    return found


@router.get("/remote-sessions/{session_id}/file-actions", dependencies=[Depends(require_owner_or_auditor)])
async def list_file_actions(session_id: UUID, db: DbSession) -> FileActionList:
    """The session's file events, oldest first, at most 500: truncated says more were recorded. Not audited: it only
    reads."""
    found = await history.facts_of(db, session_id)
    if found is None:
        raise HTTPException(404, "not_found")
    row, _ = found
    rows, truncated = await file_events.file_actions(db, session_id, since=row.started_at)
    return FileActionList(items=[_file_action(event) for event in rows], truncated=truncated)


def _file_action(event: AuditEvent) -> FileActionOut:
    detail = event.result_detail or {}
    return FileActionOut(
        seq=event.seq,
        time=event.time,
        action=event.action,
        result=event.result,
        actor_name=event.actor_name,
        path=detail.get("path"),
        new_path=detail.get("new_path"),
        kind=detail.get("kind"),
        size=detail.get("size"),
        sha256=detail.get("sha256"),
        reason=detail.get("reason") if event.result == Result.FAILURE else None,
        via=detail.get("via"),
        bytes_sent=detail.get("bytes_sent"),
        overwrite=detail.get("overwrite", False),
        replaced=detail.get("replaced"),
        before=detail.get("before"),
        link_target=detail.get("link_target"),
        direction=detail.get("direction"),
    )


@router.get("/remote-sessions/{session_id}/recording", dependencies=[Depends(require_owner_or_auditor)])
async def replay_recording(session_id: UUID, request: Request, db: DbSession, user: CurrentUser) -> StreamingResponse:
    """The ended session's recording as one stream, decrypted piece by piece, never cached and never offered as a
    download: a terminal's in the recording format, a desktop's as a Guacamole dump marked X-Recording-Format:
    guacamole. A GET changes no state, so it records remote_session.recording_played with record_alone before the
    stream starts and declares no audited(). The recording's key is opened by the executor's vault door. A live
    session: 409 still_live; a deleted recording: 410 recording_deleted; none was made: 410 not_recorded; a key that
    does not open: 409 undecryptable; a vault door that does not hand it over: 503 vault_unavailable."""
    found = await history.facts_of(db, session_id)
    if found is None:
        raise HTTPException(404, "not_found")
    row, facts = found
    if row.ended_at is None:
        raise HTTPException(409, "still_live")
    if row.recording_deleted_at is not None:
        raise HTTPException(410, "recording_deleted")
    if row.recording_key is None:
        raise HTTPException(410, "not_recorded")
    try:
        key = (await door().recording_key(row.id)).reveal()
    except OpeningNotFound:  # deleted since the row was read
        raise HTTPException(410, "recording_deleted") from None
    except VaultError as error:
        reason = reason_of(error)
        raise HTTPException(503 if reason == "vault_unavailable" else 409, reason) from None
    await record_alone(
        sessions.session_event(
            actions.REMOTE_SESSION_RECORDING_PLAYED,
            facts,
            actor_of(user),
            source=source_of(request, auth_method="password", mfa=True),
        )
    )
    if row.protocol == "ssh":
        return StreamingResponse(
            recording.stream(row.id, key), media_type="application/octet-stream", headers={"Cache-Control": "no-store"}
        )
    return StreamingResponse(
        recording.guac_stream(row.id, key, row.recording_bytes),
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store", "X-Recording-Format": "guacamole"},
    )


@router.post(
    "/remote-sessions/{session_id}/terminate",
    dependencies=[Depends(require_owner), audited(actions.REMOTE_SESSION_TERMINATED)],
)
async def terminate_session(
    session_id: UUID, request: Request, db: DbSession, user: CurrentUser, body: TerminateIn | None = None
) -> TerminateOut:
    """Records remote_session.terminated, asks the session's bridge to end it, and waits up to TERMINATE_WAIT seconds
    for its row to close: closed says whether it did. A session not live in this process: 409 not_live."""
    live_session = live.get(session_id)
    if live_session is None:
        raise HTTPException(409, "not_live")
    reason = body.reason if body else None
    await record(
        db,
        sessions.session_event(
            actions.REMOTE_SESSION_TERMINATED,
            live_session.facts,
            actor_of(user),
            source=source_of(request, auth_method="password", mfa=True),
            reason=reason,
        ),
    )
    # Commit first, as the bridge's close records its event under the same chain lock.
    await db.commit()
    live_session.request_end(user.name, reason)
    try:
        await asyncio.wait_for(live_session.closed.wait(), TERMINATE_WAIT)
    except TimeoutError:
        return TerminateOut(closed=False)
    return TerminateOut(closed=True)
