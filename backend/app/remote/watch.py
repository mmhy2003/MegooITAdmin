"""WS /api/ws/terminal/watch: an Owner watches a live terminal session of this process, read only. Nothing a watcher
sends reaches the shell or the recording.

Browser to backend:
    {"type":"watch","session_id"}, once and first, within WATCH_TIMEOUT seconds. Every frame after it is dropped.
Backend to browser:
    {"type":"refused","detail"}: nothing is watched. detail is forbidden (not an Owner), not_found, not_live (the
        session ended, or runs in no session of this process), not_a_terminal (a live desktop), too_many_watchers
        (live.MAX_WATCHERS watch it already) or invalid_message.
    {"type":"watching","cols","rows"}: the person's terminal size now; then the session's last live.TAIL_BYTES of
        output as one binary frame, when there is any.
    Binary frames: the session's output, as the person's browser gets it.
    {"type":"resize","cols","rows"}: the person resized their terminal.
    {"type":"ended","reason"}: the watch ended: the session's end reason; too_slow when the watcher fell more than
        live.WATCHER_QUEUE_BYTES behind; signed_out or forbidden when the recheck found the watcher signed out or no
        longer an Owner.
Close codes:
    4401 not signed in, at the handshake or a recheck every RECHECK_EVERY seconds; 1011 an audit event cannot be
    recorded; 1000 otherwise. A foreign Origin is refused with 403.

A watch that is not an Owner's is an access.denied event; a watch that starts is a remote_session.watched event.

Tasks of a watch, in one TaskGroup: _pump (the watcher's queue to the browser), _drop (the browser's frames, until it
leaves) and _recheck. Each ends the watch by raising terminal._Ended, and the others are cancelled.
"""

import asyncio
import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, ValidationError

from app.access.actions import ACCESS_DENIED
from app.audit import Event, Result, Source, Target, source_of
from app.auth.service import actor_of
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.db import SessionLocal
from app.remote import actions, live, sessions
from app.remote.live import LiveSession, TooManyWatchers, Watcher
from app.remote.models import RemoteSession
from app.remote.terminal import (
    AUDIT_CLOSE,
    INVALID,
    NORMAL,
    _AuditFailed,
    _close,
    _Ended,
    _finish,
    _receive,
    _record,
    _Refused,
)

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTE = "WS /api/ws/terminal/watch"
WATCH_TIMEOUT = 10.0
RECHECK_EVERY = 30.0
MAX_TEXT = 4096


class WatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["watch"]
    session_id: UUID


async def _asked(websocket: WebSocket) -> WatchIn:
    """The browser's watch, within WATCH_TIMEOUT seconds; anything else is refused invalid_message."""
    try:
        async with asyncio.timeout(WATCH_TIMEOUT):
            message = await _receive(websocket)
    except TimeoutError:
        raise _Refused(INVALID) from None
    if not isinstance(message, str) or len(message) > MAX_TEXT:
        raise _Refused(INVALID)
    try:
        return WatchIn.model_validate_json(message)
    except ValidationError:
        raise _Refused(INVALID) from None


async def _join(signed: SocketSession, asked: WatchIn, source: Source) -> tuple[LiveSession, Watcher]:
    """The live session and a new watcher of it, when an Owner asks. Otherwise records a refused Owner check, and
    raises _Refused."""
    if not signed.access.is_owner:
        await _record(
            Event(
                action=ACCESS_DENIED,
                actor=actor_of(signed.user),
                result=Result.FAILURE,
                target=Target(type="remote_session", id=str(asked.session_id)),
                result_detail={"required": "owner", "route": ROUTE},
                source=source,
            )
        )
        raise _Refused("forbidden")
    live_session = live.get(asked.session_id)
    if live_session is None:
        async with SessionLocal() as db:
            row = await db.get(RemoteSession, asked.session_id)
        raise _Refused("not_found" if row is None else "not_live")
    if live_session.protocol != "ssh":
        raise _Refused("not_a_terminal")
    try:
        return live_session, live_session.add_watcher()
    except TooManyWatchers:
        raise _Refused("too_many_watchers") from None


async def _pump(websocket: WebSocket, watcher: Watcher) -> None:
    """Sends the watcher's queue to the browser: output, resizes and, last, why it ended."""
    while True:
        kind, value = await watcher.next()
        try:
            if kind == "data":
                await websocket.send_bytes(value)
            elif kind == "resize":
                await websocket.send_json({"type": "resize", "cols": value[0], "rows": value[1]})
            else:
                raise _Ended(value, NORMAL)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _drop(websocket: WebSocket) -> None:
    """Reads and drops every frame of the browser, until it leaves."""
    while True:
        try:
            await _receive(websocket)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _recheck(signed: SocketSession) -> None:
    """Ends the watch once the watcher signed out or is no longer an Owner."""
    while True:
        await asyncio.sleep(RECHECK_EVERY)
        fresh = await recheck(signed)
        if fresh is None:
            raise _Ended("signed_out", NOT_SIGNED_IN_CLOSE)
        if not fresh.access.is_owner:
            raise _Ended("forbidden", NORMAL)


async def _watch(websocket: WebSocket, signed: SocketSession, live_session: LiveSession, watcher: Watcher,
                 source: Source) -> None:
    """Records the watch, sends the size and the tail, then the live session until a task ends the watch."""
    # Taken before any await: what the session prints from now on is in the watcher's queue, not in this tail.
    tail, cols, rows = bytes(live_session.tail), live_session.cols, live_session.rows
    try:
        await _record(
            sessions.session_event(actions.REMOTE_SESSION_WATCHED, live_session.facts, actor_of(signed.user),
                                   source=source)
        )
    except _AuditFailed:
        await _close(websocket, AUDIT_CLOSE)
        return
    try:
        await websocket.send_json({"type": "watching", "cols": cols, "rows": rows})
        if tail:
            await websocket.send_bytes(tail)
    except WebSocketDisconnect:
        return
    ended = _Ended("error", NORMAL, tell=False)
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(_pump(websocket, watcher))
            group.create_task(_drop(websocket))
            group.create_task(_recheck(signed))
    except* _Ended as ends:
        ended = ends.exceptions[0]
    except* Exception as failed:
        logger.error("Ended a watch of a terminal session after an error", exc_info=failed.exceptions[0])
    if ended.tell:
        await _finish(websocket, {"type": "ended", "reason": ended.reason}, ended.code)
    elif ended.code is not None:
        await _close(websocket, ended.code)


@router.websocket("/ws/terminal/watch")
@signed_in_socket
async def watch_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """An Owner watches a live terminal session, read only (see the module's docstring)."""
    source = source_of(websocket, auth_method="password", mfa=True)
    try:
        asked = await _asked(websocket)
        live_session, watcher = await _join(signed, asked, source)
    except _Refused as refused:
        await _finish(websocket, {"type": "refused", "detail": refused.detail})
        return
    except _AuditFailed:
        await _close(websocket, AUDIT_CLOSE)
        return
    except WebSocketDisconnect:
        return
    try:
        await _watch(websocket, signed, live_session, watcher, source)
    finally:
        live_session.remove_watcher(watcher)
