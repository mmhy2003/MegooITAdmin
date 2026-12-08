"""WS /api/ws/terminal: a login shell on a server, as one of the accounts its terminal allows, signed in with the
platform's key. The key stays in the backend: no message carries it. One socket is one terminal and one session.

Browser to backend:
    {"type":"open","server_id","account","reason","cols","rows"}, once and first, within OPEN_TIMEOUT seconds. The
        reason is trimmed and at most 500 characters; columns and rows go from 1 to 1,000.
    {"type":"resize","cols","rows"} once the shell is up. Another text message is ignored.
    Binary frames of at most MAX_FRAME bytes: what the person types.
Backend to browser:
    {"type":"refused","detail"}: nothing was connected. detail is not_found, forbidden, not_an_ssh_server,
        host_key_not_pinned, host_key_changed, account_not_allowed, too_many_sessions, outside_allowed_hours,
        reason_required, second_factor_required or invalid_message.
    {"type":"accepted"}: the open is allowed and the backend connects.
    {"type":"failed","detail"}: the connection or the shell did not open: unreachable, key_refused, ssh_error,
        host_key_changed or vault_unavailable (the vault door did not hand over the platform's SSH key, or the
        session's recording key cannot be sealed: no master key is registered).
    {"type":"opened","session_id","idle_seconds","file_transfer"}: the shell is up and its row recorded; bytes flow
        from now. file_transfer is the group's File transfer switch at open.
    Binary frames: the shell's output, each sent before the next is read, so a slow browser holds the SSH window back.
    {"type":"watchers","count"}: how many Owners watch the session now, whenever it changes.
    {"type":"active"}: a file action moved the idle clock; sent at most every ACTIVE_EVERY seconds.
    {"type":"ended","reason","exit_status","duration_seconds","note"}: the session ended, for one of these reasons:
        exited: the shell ended; exit_status is its status, or null after a signal.
        idle: nothing was typed, and no file acted on, for the group's idle timeout, as it was at open, while no
            transfer ran. Resizes are not typing.
        signed_out: the recheck found the person's session ended; the socket then closes with 4401.
        forbidden: the recheck found Connect SSH no longer held in the server's current group.
        not_found: the recheck found the server deleted, or in a group the person no longer sees.
        account_not_allowed: the recheck found the account no longer in the server's terminal accounts.
        connection_lost: the SSH connection or channel broke.
        terminated: an Owner ended it; note is what they wrote, or null. It is null for every other reason.
        recording_failed: a piece of the recording could not be written.
        recording_limit: the session passed its cap of recorded terminal data, RECORDING_MAX_MB.
        error: an unexpected failure of the bridge, logged.
    A browser that leaves, or sends a frame over MAX_FRAME or a text over MAX_TEXT, ends it as disconnected, and gets
    nothing.
Close codes:
    4401 not signed in, at the handshake or a recheck every RECHECK_EVERY seconds; 1009 a frame over MAX_FRAME or a
    text over MAX_TEXT; 1011 an audit event cannot be recorded; 1000 otherwise. A foreign Origin is refused with 403.

Every refusal after the server is found, and every failure, is a remote_session.opened failure event without a row; a
hidden group or a missing Connect SSH is an access.denied event instead. A shell that opened is a remote_sessions row,
inserted with its opened event, and closed with its remote_session.closed event once the shell and the connection are
closed.

Every session is recorded: what is typed goes to the Recorder before the shell, and what the shell prints before the
browser. It is a LiveSession of app.remote.live while it runs, which feeds its watchers the output and the resizes and
takes an Owner's request to end. Its recording's size, and who ended it, are stored on the row as it closes.

Tasks of an open session, in one TaskGroup: _to_shell (the browser's frames and resizes), _to_browser (the shell's
output), _idle (every WATCH_EVERY seconds), _recheck (every RECHECK_EVERY seconds), _flush (the recording, every
recording.FLUSH_EVERY seconds), _tell_watchers (the watchers message), _tell_active (the active message) and _wait_end
(an Owner's request to end). Each ends the session by raising _Ended, and the others are cancelled. One lock orders the
sends of the tasks.

The session's SessionFiles (app.remote.files) works on the same connection. It closes after the shell and before the
connection, so a transfer still running then fails.
"""

import asyncio
import logging
import time
from contextlib import AsyncExitStack
from collections.abc import Awaitable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from app.access.actions import ACCESS_DENIED
from app.access.permissions import Permission
from app.access.servers import record_hidden
from app.audit import Actor, Event, Result, Source, Target, record_alone, source_of
from app.auth import clock
from app.auth.service import actor_of
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.db import SessionLocal
from app.inventory.connection import ConnectionRefused, open_connection
from app.inventory.models import Server, ServerGroup
from app.core.config import get_settings
from app.remote import live, recording, sessions, verification
from app.remote.files import SessionFiles
from app.remote.live import LiveSession
from app.remote.policy import SessionPolicy, clean_reason, first_refusal, policy_of
from app.remote.recording import Recorder, RecordingFailed, RecordingLimit
from app.ssh import client
from app.vault.door import VaultUnavailable

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTE = "WS /api/ws/terminal"
OPEN_TIMEOUT = 10.0
RECHECK_EVERY = 30.0
KEEPALIVE = 30.0
WATCH_EVERY = 1.0
ACTIVE_EVERY = 10.0
MAX_FRAME = 65_536
MAX_TEXT = 4096
MAX_REASON = 500
NORMAL = 1000
TOO_LARGE = 1009
AUDIT_CLOSE = 1011
INVALID = "invalid_message"

Size = Annotated[int, Field(ge=1, le=client.MAX_TERM_SIZE)]


def idle_seconds(minutes: int) -> float:
    """Seconds without input after which a session of a group with this idle timeout ends."""
    return minutes * 60.0


class OpenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["open"]
    server_id: UUID
    account: Annotated[str, StringConstraints(max_length=32)]
    reason: Annotated[str, StringConstraints(max_length=2000)] | None
    cols: Size
    rows: Size

    @field_validator("reason")
    @classmethod
    def _cleaned(cls, reason: str | None) -> str | None:
        reason = clean_reason(reason)
        if reason is not None and len(reason) > MAX_REASON:
            raise ValueError(f"a reason is at most {MAX_REASON} characters")
        return reason


class ResizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["resize"]
    cols: Size
    rows: Size


class _Refused(Exception):
    """The open is refused with this detail, before anything connects."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class _AuditFailed(Exception):
    """An audit event of the open could not be recorded: the socket closes with AUDIT_CLOSE."""


class _Ended(Exception):
    """Ends an open session with this reason. The code closes the socket, None when the browser has gone; `tell`
    sends the ended message before it."""

    def __init__(self, reason: str, code: int | None, exit_status: int | None = None, *, tell: bool = True) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.exit_status = exit_status
        self.tell = tell and code is not None


async def _close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code)
    except (RuntimeError, WebSocketDisconnect):  # already closed, or the browser has gone
        pass


async def _finish(websocket: WebSocket, message: dict, code: int = NORMAL) -> None:
    """Sends the last message and closes, unless the browser has gone."""
    try:
        await websocket.send_json(message)
    except WebSocketDisconnect:
        return
    await _close(websocket, code)


async def _receive(websocket: WebSocket) -> bytes | str:
    """The browser's next frame: bytes for a binary one, else its text. WebSocketDisconnect once it has gone."""
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", NORMAL))
    if message.get("bytes") is not None:
        return message["bytes"]
    return message.get("text") or ""


async def _record(event: Event) -> None:
    try:
        await record_alone(event)
    except Exception:
        logger.exception("Closed a terminal socket, the audit event %s cannot be recorded", event.action)
        raise _AuditFailed() from None


async def _asked(websocket: WebSocket) -> OpenIn:
    """The browser's open, within OPEN_TIMEOUT seconds; anything else is refused invalid_message."""
    try:
        async with asyncio.timeout(OPEN_TIMEOUT):
            message = await _receive(websocket)
    except TimeoutError:
        raise _Refused(INVALID) from None
    if not isinstance(message, str) or len(message) > MAX_TEXT:
        raise _Refused(INVALID)
    try:
        return OpenIn.model_validate_json(message)
    except ValidationError:
        raise _Refused(INVALID) from None


async def _admit(
    signed: SocketSession, asked: OpenIn, websocket: WebSocket, source: Source
) -> tuple[Server, SessionPolicy]:
    """The server and its group's policy when the person may open this terminal now. Otherwise records why, unless the
    server does not exist, and raises _Refused."""
    async with SessionLocal() as db:
        server = await db.get(Server, asked.server_id)
        if server is None:
            raise _Refused("not_found")
        group = await db.get(ServerGroup, server.server_group_id)
        fresh = await verification.fresh_until(db, signed.session_id, group.id) is not None
    user, access = signed.user, signed.access
    if not access.sees(group.id):
        try:
            await record_hidden(websocket, user, ROUTE, [server.id])
        except Exception:
            logger.exception("Closed a terminal socket, an access.denied event cannot be recorded")
            raise _AuditFailed() from None
        raise _Refused("not_found")
    if not access.allows(Permission.CONNECT_SSH, group.id):
        await _record(
            Event(
                action=ACCESS_DENIED,
                actor=actor_of(user),
                result=Result.FAILURE,
                target=Target(type="server", id=str(server.id), name=server.name),
                context={"server_group_id": str(group.id)},
                result_detail={"required": Permission.CONNECT_SSH.value, "route": ROUTE},
                source=source,
            )
        )
        raise _Refused("forbidden")
    policy = policy_of(group)
    refusal = first_refusal(
        server=server,
        account=asked.account,
        open_count=await sessions.open_count(user.id),
        max_open=sessions.MAX_OPEN,
        policy=policy,
        reason=asked.reason,
        fresh=fresh,
        now=clock.now(),
    )
    if refusal is not None:
        await _record(
            sessions.attempt_event(
                server, user, account=asked.account, reason=asked.reason, source=source, refusal=refusal
            )
        )
        raise _Refused(refusal)
    return server, policy


def _too_large() -> _Ended:
    return _Ended("disconnected", TOO_LARGE, tell=False)


async def _recorded(step: Awaitable[None]) -> None:
    """Awaits a step of the recorder: a session past its cap, or a piece not written, ends."""
    try:
        await step
    except RecordingLimit:
        raise _Ended("recording_limit", NORMAL) from None
    except RecordingFailed:
        raise _Ended("recording_failed", NORMAL) from None


async def _to_shell(websocket: WebSocket, shell: client.Shell, recorder: Recorder, live_session: LiveSession) -> None:
    """Records the browser's binary frames and types them into the shell, and applies its resizes. Only a binary frame
    is typing; it moves the idle clock without touch(), as the browser knows it typed."""
    while True:
        try:
            message = await _receive(websocket)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None
        if isinstance(message, bytes):
            if len(message) > MAX_FRAME:
                raise _too_large()
            live_session.last_active = time.monotonic()
            await _recorded(recorder.input(message))
            try:
                await shell.write(message)
            except client.SshError:
                raise _Ended("connection_lost", NORMAL) from None
            continue
        if len(message) > MAX_TEXT:
            raise _too_large()
        try:
            resize = ResizeIn.model_validate_json(message)
        except ValidationError:
            continue
        try:
            shell.resize(resize.cols, resize.rows)
        except client.SshError:
            raise _Ended("connection_lost", NORMAL) from None
        await recorder.resize(resize.cols, resize.rows)
        live_session.resize(resize.cols, resize.rows)


async def _to_browser(
    websocket: WebSocket, shell: client.Shell, recorder: Recorder, live_session: LiveSession, send_lock: asyncio.Lock
) -> None:
    """Records the shell's output, gives it to the watchers and sends it, awaiting each send. The end of the output is
    the shell's exit."""
    while True:
        try:
            output = await shell.read()
        except client.SshError:
            raise _Ended("connection_lost", NORMAL) from None
        if not output:
            raise _Ended("exited", NORMAL, await shell.exit_status())
        await _recorded(recorder.output(output))
        live_session.output(output)
        try:
            async with send_lock:
                await websocket.send_bytes(output)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _idle(live_session: LiveSession, idle_after: float) -> None:
    """Ends the session once it was not active for idle_after seconds and no transfer runs."""
    while True:
        await asyncio.sleep(WATCH_EVERY)
        if live_session.transfers_running() == 0 and time.monotonic() - live_session.last_active >= idle_after:
            raise _Ended("idle", NORMAL)


async def _recheck(signed: SocketSession, server_id: UUID, account: str) -> None:
    """Ends the session once the person signed out, or may no longer open this terminal on the server as it is now."""
    while True:
        await asyncio.sleep(RECHECK_EVERY)
        fresh = await recheck(signed)
        if fresh is None:
            raise _Ended("signed_out", NOT_SIGNED_IN_CLOSE)
        async with SessionLocal() as db:
            server = await db.get(Server, server_id)
        if server is None or not fresh.access.sees(server.server_group_id):
            raise _Ended("not_found", NORMAL)
        if not fresh.access.allows(Permission.CONNECT_SSH, server.server_group_id):
            raise _Ended("forbidden", NORMAL)
        if account not in server.connection_settings.get("terminal_accounts", []):
            raise _Ended("account_not_allowed", NORMAL)


async def _flush(recorder: Recorder) -> None:
    """Writes what the recorder holds as its next piece, every FLUSH_EVERY seconds."""
    while True:
        await asyncio.sleep(recording.FLUSH_EVERY)
        await _recorded(recorder.flush())


async def _tell_watchers(websocket: WebSocket, live_session: LiveSession, send_lock: asyncio.Lock) -> None:
    """Tells the person how many watch the session, whenever that changes."""
    while True:
        await live_session.watchers_changed.wait()
        live_session.watchers_changed.clear()
        try:
            async with send_lock:
                await websocket.send_json({"type": "watchers", "count": len(live_session.watchers)})
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _tell_active(websocket: WebSocket, live_session: LiveSession, send_lock: asyncio.Lock) -> None:
    """Tells the browser a file action moved the idle clock, at most every ACTIVE_EVERY seconds."""
    while True:
        await live_session.activity.wait()
        live_session.activity.clear()
        try:
            async with send_lock:
                await websocket.send_json({"type": "active"})
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None
        await asyncio.sleep(ACTIVE_EVERY)


async def _wait_end(live_session: LiveSession) -> None:
    """Ends the session once an Owner asks."""
    await live_session.end_requested.wait()
    raise _Ended("terminated", NORMAL)


async def _bridge(
    websocket: WebSocket,
    signed: SocketSession,
    asked: OpenIn,
    shell: client.Shell,
    opened: sessions.Opened,
    policy: SessionPolicy,
    recorder: Recorder,
    live_session: LiveSession,
) -> _Ended:
    """Tells the browser the session opened, then moves bytes both ways until a task ends the session. The idle
    timeout is the policy's at open."""
    idle_after = idle_seconds(policy.idle_minutes)
    message = {"type": "opened", "session_id": str(opened.id), "idle_seconds": idle_after,
               "file_transfer": policy.file_transfer}
    try:
        await websocket.send_json(message)
    except WebSocketDisconnect:
        return _Ended("disconnected", None)
    ended = _Ended("error", NORMAL)
    send_lock = asyncio.Lock()
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(_to_shell(websocket, shell, recorder, live_session))
            group.create_task(_to_browser(websocket, shell, recorder, live_session, send_lock))
            group.create_task(_idle(live_session, idle_after))
            group.create_task(_recheck(signed, asked.server_id, asked.account))
            group.create_task(_flush(recorder))
            group.create_task(_tell_watchers(websocket, live_session, send_lock))
            group.create_task(_tell_active(websocket, live_session, send_lock))
            group.create_task(_wait_end(live_session))
    except* _Ended as ends:
        ended = ends.exceptions[0]
    except* Exception as failed:
        logger.error("Ended a terminal session after an error", exc_info=failed.exceptions[0])
    return ended


async def _close_row(
    opened: sessions.Opened,
    ended: _Ended,
    recorder: Recorder | None,
    live_session: LiveSession | None,
    *,
    ended_by_name: str | None,
    end_note: str | None,
    actor: Actor,
    source: Source,
) -> int:
    """Writes the recording's last piece, then closes the row with the recording's size: none when the last piece
    could not be written, as the size would claim the stored pieces whole. The LiveSession ends, tells its watchers
    why, and leaves the registry either way. Returns the seconds close_session returns."""
    try:
        stored = None
        if recorder is not None:
            try:
                stored = await recorder.finish()
            except Exception:
                logger.exception("Could not write the last piece of a terminal session's recording")
        return await sessions.close_session(
            opened,
            end_reason=ended.reason,
            exit_status=ended.exit_status,
            actor=actor,
            source=source,
            recording_bytes=stored,
            ended_by_name=ended_by_name,
            end_note=end_note,
        )
    finally:
        if live_session is not None:
            live_session.end(ended.reason)
            live.unregister(opened.id)
            live_session.closed.set()


async def _session(
    websocket: WebSocket, signed: SocketSession, asked: OpenIn, server: Server, policy: SessionPolicy, source: Source
) -> None:
    """Connects, opens the shell, its row, its recording and its LiveSession, bridges it, then closes the shell, the
    session's files, the connection, the recording and the row, in that order."""
    actor = actor_of(signed.user)
    try:
        await websocket.send_json({"type": "accepted"})
    except WebSocketDisconnect:
        return
    opened: sessions.Opened | None = None
    recorder: Recorder | None = None
    live_session: LiveSession | None = None
    try:
        async with AsyncExitStack() as stack:
            conn = await stack.enter_async_context(
                open_connection(server, actor=actor, source=source, username=asked.account, keepalive=KEEPALIVE)
            )
            files = SessionFiles(conn)
            stack.push_async_callback(files.close)
            shell = await stack.enter_async_context(client.shell(conn, asked.cols, asked.rows))
            try:
                opened = await sessions.open_session(
                    server, signed.user, account=asked.account, reason=asked.reason, source=source
                )
            except VaultUnavailable:
                raise  # the shell and the connection close, and the attempt fails vault_unavailable below
            except Exception:
                logger.exception("Closed a terminal socket, its session cannot be recorded")
                ended = _Ended("error", AUDIT_CLOSE)
            else:
                max_bytes = get_settings().recording_max_bytes()
                recorder = Recorder(opened.id, opened.key, max_bytes=max_bytes, cols=asked.cols, rows=asked.rows)
                facts = sessions.SessionFacts(
                    opened.id, server.id, server.name, server.server_group_id, signed.user.id, signed.user.name
                )
                live_session = live.new_live(
                    facts, asked.cols, asked.rows, account=asked.account, auth_session_id=signed.session_id, files=files
                )
                live.register(live_session)
                ended = await _bridge(websocket, signed, asked, shell, opened, policy, recorder, live_session)
    except (ConnectionRefused, client.SshFailure, VaultUnavailable) as error:
        if opened is not None:  # closing the connection failed: the session ran
            ended = _Ended("connection_lost", NORMAL)
        else:
            refused = isinstance(error, ConnectionRefused)
            if refused:
                detail = error.detail
            elif isinstance(error, VaultUnavailable):  # the recording's key could not be sealed
                detail = "vault_unavailable"
            else:
                detail = error.reason
            event = sessions.attempt_event(
                server, signed.user, account=asked.account, reason=asked.reason, source=source, refusal=detail
            )
            try:
                await _record(event)
            except _AuditFailed:
                await _close(websocket, AUDIT_CLOSE)
                return
            await _finish(websocket, {"type": "refused" if refused else "failed", "detail": detail})
            return

    code = ended.code
    if opened is not None:
        by_name = note = None
        if ended.reason == "terminated" and live_session is not None:
            by_name, note = live_session.ended_by_name, live_session.end_note
        try:
            seconds = await _close_row(
                opened, ended, recorder, live_session, ended_by_name=by_name, end_note=note, actor=actor, source=source
            )
        except Exception:
            logger.exception("Closed a terminal socket, the end of its session cannot be recorded")
            code = None if code is None else AUDIT_CLOSE
        else:
            if ended.tell:
                message = {"type": "ended", "reason": ended.reason, "exit_status": ended.exit_status,
                           "duration_seconds": seconds, "note": note}
                try:
                    await websocket.send_json(message)
                except WebSocketDisconnect:
                    code = None
    if code is not None:
        await _close(websocket, code)


@router.websocket("/ws/terminal")
@signed_in_socket
async def terminal_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """A login shell on a server the person may open a terminal on (see the module's docstring)."""
    source = source_of(websocket, auth_method="password", mfa=True)
    try:
        asked = await _asked(websocket)
        server, policy = await _admit(signed, asked, websocket, source)
    except _Refused as refused:
        await _finish(websocket, {"type": "refused", "detail": refused.detail})
        return
    except _AuditFailed:
        await _close(websocket, AUDIT_CLOSE)
        return
    except WebSocketDisconnect:
        return
    await _session(websocket, signed, asked, server, policy, source)
