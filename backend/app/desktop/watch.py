"""WS /api/ws/desktop/watch: an Owner watches a live desktop of this process, read only. The watcher is a second,
read-only connection to guacd that joins the desktop's: guacd brings it up to date, so the backend keeps no screen.
Nothing a watcher sends reaches guacd but flow control, and nothing of it reaches the recording.

Browser to backend:
    {"type":"watch","session_id"}, once and first, within app.remote.watch.WATCH_TIMEOUT seconds.
    Binary frames of at most socket.MAX_FRAME bytes, each holding whole Guacamole instructions: only the flow control
        of filter.WATCHER_TO_GUACD (sync, ack, nop) reaches guacd, the rest is dropped. A text message is dropped.
Backend to browser:
    {"type":"refused","detail"}: nothing is watched. detail is forbidden (not an Owner), not_found, not_live (the
        session ended, or runs in no session of this process), not_a_desktop (a live terminal), too_many_watchers
        (live.MAX_WATCHERS watch it already) or invalid_message.
    {"type":"watching","protocol"}: the watch joined the desktop's guacd connection.
    Binary frames: guacd's drawing and flow control (app.desktop.filter.GuacdFilter for a watcher), never a clipboard,
        file or other stream.
    {"type":"ended","reason"}: the watch ended: the session's end reason; too_slow when the watcher fell more than
        live.WATCHER_QUEUE_BYTES behind; signed_out or forbidden when the recheck found the watcher signed out or no
        longer an Owner; desktop_error when guacd could not join the desktop; connection_lost when guacd ended the
        watcher's connection and the session did not end within END_GRACE seconds.
Close codes:
    4401 not signed in, at the handshake or a recheck every app.remote.watch.RECHECK_EVERY seconds; 1009 a frame
    over MAX_FRAME or a text over MAX_TEXT; 1007 a frame that is not Guacamole instructions; 1011 an audit event cannot
    be recorded; 1000 otherwise. A foreign Origin is refused with 403.

A watch that is not an Owner's is an access.denied event; a watch that starts is a remote_session.watched event.

Tasks of a watch, in one TaskGroup: _pump (guacd to the watcher, through a queue), _from_watcher (the browser's
frames), _ended (the session's end) and _recheck (app.remote.watch's, as is _asked). Each ends the watch by raising
terminal._Ended, and the others are cancelled. The joined connection is closed and the watcher removed once it ended.
"""

import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.access.actions import ACCESS_DENIED
from app.audit import Event, Result, Source, Target, source_of
from app.auth.service import actor_of
from app.auth.socket import SocketSession, signed_in_socket
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.desktop import guac
from app.desktop.filter import WATCHER_TO_GUACD, BrowserFilter, GuacdFilter, Verdict
from app.desktop.guac import GuacdConnection, GuacdError, GuacdUnavailable, GuacProtocolError, ScreenSize
from app.desktop.socket import INVALID_DATA, MAX_FRAME, MAX_TEXT
from app.remote import actions, live, sessions
from app.remote.live import TOO_SLOW, LiveSession, TooManyWatchers, Watcher
from app.remote.models import RemoteSession
from app.remote.terminal import (
    AUDIT_CLOSE,
    NORMAL,
    TOO_LARGE,
    _AuditFailed,
    _close,
    _Ended,
    _finish,
    _receive,
    _record,
    _Refused,
)
from app.remote.watch import WatchIn, _asked, _recheck

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTE = "WS /api/ws/desktop/watch"
JOIN_SIZE = ScreenSize(1024, 768, 96)
END_GRACE = 5.0

async def _join(signed: SocketSession, asked: WatchIn, source: Source) -> tuple[LiveSession, Watcher]:
    """The live desktop and a new watcher of it, when an Owner asks. Otherwise records a refused Owner check, and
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
    if live_session.protocol == "ssh":
        raise _Refused("not_a_desktop")
    try:
        return live_session, live_session.add_watcher()
    except TooManyWatchers:
        raise _Refused("too_many_watchers") from None


async def _read_guacd(conn: GuacdConnection, frames: Watcher, live_session: LiveSession) -> None:
    """Queues guacd's instructions a watcher may get. A watcher more than WATCHER_QUEUE_BYTES behind ends too_slow.
    Once guacd ends the joined connection, waits END_GRACE seconds for the session's end, which _ended tells."""
    guacd_filter = GuacdFilter(role="watcher", clipboard=False)
    while True:
        try:
            instruction, raw = await conn.read()
        except (guac.GuacdClosed, GuacProtocolError):
            break
        if guacd_filter.check(instruction) != Verdict.FORWARD:
            continue
        if not frames.push(("data", raw)):
            raise _Ended(TOO_SLOW, NORMAL)
        if instruction.opcode in ("error", "disconnect"):
            break
    try:
        async with asyncio.timeout(END_GRACE):
            await live_session.closed.wait()
    except TimeoutError:
        raise _Ended("connection_lost", NORMAL) from None
    # The session ended: its reason is in the watcher's queue already, for _ended.
    await asyncio.Event().wait()


async def _send(websocket: WebSocket, frames: Watcher) -> None:
    """Sends the queued instructions to the browser, one frame each."""
    while True:
        kind, value = await frames.next()
        if kind == "ended":
            raise _Ended(value, NORMAL)
        try:
            await websocket.send_bytes(value)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _pump(websocket: WebSocket, conn: GuacdConnection, live_session: LiveSession) -> None:
    """guacd to the watcher: what the watcher filter forwards, through a queue capped at WATCHER_QUEUE_BYTES."""
    frames = Watcher()
    async with asyncio.TaskGroup() as group:
        group.create_task(_read_guacd(conn, frames, live_session))
        group.create_task(_send(websocket, frames))


async def _from_watcher(websocket: WebSocket, conn: GuacdConnection) -> None:
    """Writes to guacd only the well-formed flow control the watcher sends; drops everything else, text included."""
    parser = guac.Parser()
    flow = BrowserFilter(clipboard=False)
    while True:
        try:
            message = await _receive(websocket)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None
        if not isinstance(message, bytes):
            if len(message) > MAX_TEXT:
                raise _Ended("disconnected", TOO_LARGE, tell=False)
            continue
        if len(message) > MAX_FRAME:
            raise _Ended("disconnected", TOO_LARGE, tell=False)
        try:
            instructions = parser.feed(message)
        except GuacProtocolError:
            raise _Ended("disconnected", INVALID_DATA, tell=False) from None
        allowed = b"".join(
            raw for instruction, raw in instructions
            if instruction.opcode in WATCHER_TO_GUACD and flow.check(instruction) == Verdict.FORWARD
        )
        if allowed:
            try:
                await conn.write(allowed)
            except guac.GuacdClosed:
                pass                    # _pump sees the end of the joined connection


async def _ended(watcher: Watcher) -> None:
    """Ends the watch with the session's end reason, which live.LiveSession.end queues."""
    while True:
        kind, value = await watcher.next()
        if kind == "ended":
            raise _Ended(value, NORMAL)


async def _watch(websocket: WebSocket, signed: SocketSession, live_session: LiveSession, watcher: Watcher,
                 source: Source) -> None:
    """Records the watch, joins the desktop's guacd connection, then sends its drawing until a task ends the watch."""
    try:
        await _record(
            sessions.session_event(actions.REMOTE_SESSION_WATCHED, live_session.facts, actor_of(signed.user),
                                   source=source)
        )
    except _AuditFailed:
        await _close(websocket, AUDIT_CLOSE)
        return
    settings = get_settings()
    try:
        conn = await guac.join_connection(live_session.guac_id, JOIN_SIZE, host=settings.guacd_host,
                                          port=settings.guacd_port)
    except (GuacdUnavailable, GuacdError, GuacProtocolError):
        logger.warning("guacd could not join a desktop for a watcher", exc_info=True)
        await _finish(websocket, {"type": "ended", "reason": "desktop_error"})
        return
    try:
        try:
            await websocket.send_json({"type": "watching", "protocol": live_session.protocol})
        except WebSocketDisconnect:
            return
        ended = _Ended("error", NORMAL, tell=False)
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(_pump(websocket, conn, live_session))
                group.create_task(_from_watcher(websocket, conn))
                group.create_task(_ended(watcher))
                group.create_task(_recheck(signed))
        except* _Ended as ends:
            ended = _first_end(ends)
        except* Exception as failed:
            logger.error("Ended a watch of a desktop after an error", exc_info=failed.exceptions[0])
    finally:
        await conn.close()
    if ended.tell:
        await _finish(websocket, {"type": "ended", "reason": ended.reason}, ended.code)
    elif ended.code is not None:
        await _close(websocket, ended.code)


def _first_end(ends: BaseExceptionGroup) -> _Ended:
    """The first _Ended of the group, out of _pump's own group too."""
    first = ends.exceptions[0]
    return _first_end(first) if isinstance(first, BaseExceptionGroup) else first


@router.websocket("/ws/desktop/watch")
@signed_in_socket
async def watch_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """An Owner watches a live desktop, read only (see the module's docstring)."""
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
