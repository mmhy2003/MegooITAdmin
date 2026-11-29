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
    {"type":"failed","detail"}: the connection or the shell did not open: unreachable, key_refused, ssh_error or
        host_key_changed.
    {"type":"opened","session_id","idle_seconds"}: the shell is up and its row recorded; bytes flow from now.
    Binary frames: the shell's output, each sent before the next is read, so a slow browser holds the SSH window back.
    {"type":"ended","reason","exit_status","duration_seconds"}: the session ended, for one of these reasons:
        exited: the shell ended; exit_status is its status, or null after a signal.
        idle: nothing was typed for the group's idle timeout, as it was at open. Resizes are not typing.
        signed_out: the recheck found the person's session ended; the socket then closes with 4401.
        forbidden: the recheck found Connect SSH no longer held in the server's current group.
        not_found: the recheck found the server deleted, or in a group the person no longer sees.
        account_not_allowed: the recheck found the account no longer in the server's terminal accounts.
        connection_lost: the SSH connection or channel broke.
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

Tasks of an open session, in one TaskGroup: _to_shell (the browser's frames and resizes), _to_browser (the shell's
output), _idle (every WATCH_EVERY seconds) and _recheck (every RECHECK_EVERY seconds). Each ends the session by raising
_Ended, and the others are cancelled.
"""

import asyncio
import logging
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from app.access.actions import ACCESS_DENIED
from app.access.permissions import Permission
from app.access.servers import record_hidden
from app.audit import Event, Result, Source, Target, record_alone, source_of
from app.auth import clock
from app.auth.service import actor_of
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.db import SessionLocal
from app.inventory.connection import ConnectionRefused, open_connection
from app.inventory.models import Server, ServerGroup
from app.remote import sessions, verification
from app.remote.policy import SessionPolicy, clean_reason, first_refusal, policy_of
from app.ssh import client

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTE = "WS /api/ws/terminal"
OPEN_TIMEOUT = 10.0
RECHECK_EVERY = 30.0
KEEPALIVE = 30.0
WATCH_EVERY = 1.0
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


@dataclass
class _Typing:
    """When the person last typed, on the monotonic clock."""

    last: float = field(default_factory=time.monotonic)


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


async def _to_shell(websocket: WebSocket, shell: client.Shell, typing: _Typing) -> None:
    """Types the browser's binary frames into the shell and applies its resizes. Only a binary frame is typing."""
    while True:
        try:
            message = await _receive(websocket)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None
        if isinstance(message, bytes):
            if len(message) > MAX_FRAME:
                raise _too_large()
            typing.last = time.monotonic()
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


async def _to_browser(websocket: WebSocket, shell: client.Shell) -> None:
    """Sends the shell's output, awaiting each send. The end of the output is the shell's exit."""
    while True:
        try:
            output = await shell.read()
        except client.SshError:
            raise _Ended("connection_lost", NORMAL) from None
        if not output:
            raise _Ended("exited", NORMAL, await shell.exit_status())
        try:
            await websocket.send_bytes(output)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _idle(typing: _Typing, idle_after: float) -> None:
    """Ends the session once nothing was typed for idle_after seconds."""
    while True:
        await asyncio.sleep(WATCH_EVERY)
        if time.monotonic() - typing.last >= idle_after:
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


async def _bridge(
    websocket: WebSocket,
    signed: SocketSession,
    asked: OpenIn,
    shell: client.Shell,
    opened: sessions.Opened,
    policy: SessionPolicy,
) -> _Ended:
    """Tells the browser the session opened, then moves bytes both ways until a task ends the session. The idle
    timeout is the policy's at open."""
    idle_after = idle_seconds(policy.idle_minutes)
    message = {"type": "opened", "session_id": str(opened.id), "idle_seconds": idle_after}
    try:
        await websocket.send_json(message)
    except WebSocketDisconnect:
        return _Ended("disconnected", None)
    ended = _Ended("error", NORMAL)
    typing = _Typing()
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(_to_shell(websocket, shell, typing))
            group.create_task(_to_browser(websocket, shell))
            group.create_task(_idle(typing, idle_after))
            group.create_task(_recheck(signed, asked.server_id, asked.account))
    except* _Ended as ends:
        ended = ends.exceptions[0]
    except* Exception as failed:
        logger.error("Ended a terminal session after an error", exc_info=failed.exceptions[0])
    return ended


async def _session(
    websocket: WebSocket, signed: SocketSession, asked: OpenIn, server: Server, policy: SessionPolicy, source: Source
) -> None:
    """Connects, opens the shell and its row, bridges it, then closes the shell, the connection and the row, in that
    order."""
    actor = actor_of(signed.user)
    try:
        await websocket.send_json({"type": "accepted"})
    except WebSocketDisconnect:
        return
    opened: sessions.Opened | None = None
    try:
        async with AsyncExitStack() as stack:
            conn = await stack.enter_async_context(
                open_connection(server, actor=actor, source=source, username=asked.account, keepalive=KEEPALIVE)
            )
            shell = await stack.enter_async_context(client.shell(conn, asked.cols, asked.rows))
            try:
                opened = await sessions.open_session(
                    server, signed.user, account=asked.account, reason=asked.reason, source=source
                )
            except Exception:
                logger.exception("Closed a terminal socket, its session cannot be recorded")
                ended = _Ended("error", AUDIT_CLOSE)
            else:
                ended = await _bridge(websocket, signed, asked, shell, opened, policy)
    except (ConnectionRefused, client.SshFailure) as error:
        if opened is not None:  # closing the connection failed: the session ran
            ended = _Ended("connection_lost", NORMAL)
        else:
            refused = isinstance(error, ConnectionRefused)
            detail = error.detail if refused else error.reason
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
        try:
            seconds = await sessions.close_session(
                opened, end_reason=ended.reason, exit_status=ended.exit_status, actor=actor, source=source
            )
        except Exception:
            logger.exception("Closed a terminal socket, the end of its session cannot be recorded")
            code = None if code is None else AUDIT_CLOSE
        else:
            if ended.tell:
                message = {"type": "ended", "reason": ended.reason, "exit_status": ended.exit_status,
                           "duration_seconds": seconds}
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
