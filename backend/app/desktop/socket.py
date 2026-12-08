"""WS /api/ws/desktop: the desktop of a server through guacd, RDP for a Windows server and VNC for a Linux one, signed
in as one of the server's desktop accounts with the password the backend keeps. No message carries the password, and
the connection's parameters are built here (app.desktop.params): from the browser come only the screen's width,
height and DPI. One socket is one desktop and one session.

Browser to backend:
    {"type":"open","server_id","account_id","reason","width","height","dpi"}, once and first, within OPEN_TIMEOUT
        seconds. The reason is trimmed and at most 500 characters; width and height go from 64 to filter.MAX_SCREEN,
        the DPI from 48 to 384.
    Binary frames of at most MAX_FRAME bytes once the desktop opened, each holding whole Guacamole instructions. Only
        those app.desktop.filter.BrowserFilter allows reach guacd, a clipboard stream once it ended (see Clipboard). A
        text message is ignored.
Backend to browser:
    {"type":"refused","detail"}: nothing was connected. detail is not_found, forbidden, desktop_off,
        host_key_not_pinned, host_key_changed (the certificate), account_not_allowed, too_many_sessions,
        outside_allowed_hours, reason_required, second_factor_required or invalid_message.
    {"type":"accepted"}: the open is allowed and the backend connects.
    {"type":"failed","detail"}: the desktop did not open: unreachable, sign_in_refused, host_key_changed (an RDP
        server presented another certificate: the server is flagged), undecryptable (the account's password cannot
        be read), vault_unavailable (the vault door did not hand over the password, or the session's recording key
        cannot be sealed: no master key is registered), guacd_unavailable or
        desktop_error.
    {"type":"opened","session_id","protocol","idle_seconds","clipboard","drive"}: the remote screen is up and its row
        recorded; instructions flow from now, those guacd sent before it first.
    Binary frames: guacd's instructions the person may get (app.desktop.filter.GuacdFilter), each sent before the next
        is read, so a slow browser holds guacd back; a clipboard stream once it ended (see Clipboard).
    {"type":"watchers","count"}: how many Owners watch the session now, whenever it changes.
    {"type":"active"}: a drive action moved the idle clock; sent at most every terminal.ACTIVE_EVERY seconds.
    {"type":"ended","reason","duration_seconds","note"}: the session ended, for one of these reasons:
        idle: no key, pointer or clipboard instruction, and no drive action, for the group's idle timeout, as it was at
            open.
        signed_out: the recheck found the person's session ended; the socket then closes with 4401.
        not_found, forbidden, desktop_off, account_not_allowed, host_key_changed: the recheck, every RECHECK_EVERY
            seconds, found the server gone or out of sight, Connect desktop lost, the server's desktop off or of
            another protocol, the account removed, or the RDP certificate flagged.
        server_closed: the desktop ended on the server's side, or the person signed out of it.
        session_conflict: another sign-in to the server took the session.
        connection_lost: the connection to guacd or to the server broke.
        terminated: an Owner ended it; note is what they wrote, or null. It is null for every other reason.
        recording_failed: a piece of the recording could not be written.
        recording_limit: the session passed its cap of recorded desktop data, DESKTOP_RECORDING_MAX_MB.
        error: an unexpected failure of the bridge, logged, or a clipboard use that cannot be recorded (closed 1011).
    A browser that leaves, or sends a frame over MAX_FRAME or a text over MAX_TEXT, ends it as disconnected, and gets
    nothing; so does one whose frames are not Guacamole instructions.
Close codes:
    4401 not signed in, at the handshake or a recheck every RECHECK_EVERY seconds; 1009 a frame over MAX_FRAME or a
    text over MAX_TEXT; 1007 a frame that is not Guacamole instructions; 1011 an audit event cannot be recorded; 1000
    otherwise. A foreign Origin is refused with 403.

Every refusal after the server is found, and every failure, is a remote_session.opened failure event without a row; a
hidden group or a missing Connect desktop is an access.denied event instead. For RDP the backend reads the server's
certificate before it connects and compares it with the pinned one; guacd is also given the pinned fingerprint, so it
refuses another certificate at its own handshake. A desktop that opened is a remote_sessions row, inserted with its
opened event once guacd sends the first frame of the remote screen (an img, then a sync), and closed with its
remote_session.closed event once guacd's connection is closed. Until that frame the backend holds what guacd sends, at
most FIRST_FRAME_HOLD bytes, for at most FIRST_FRAME_TIMEOUT seconds, and sends guacd a nop every KEEPALIVE_EVERY
seconds, as guacd drops a user that sends nothing.

Every desktop is recorded: what guacd sends the person goes to the Recorder before the browser, and so do the person's
pointer instructions, so the replay shows the pointer. Keys are never recorded. The pieces are larger than a
terminal's (DESKTOP_FLUSH_BYTES). It is a LiveSession of app.remote.live while it runs, with its guacd connection id,
which takes an Owner's request to end.

Clipboard: the group's switch, as it was at open. Off, guacd gets disable-copy and disable-paste and both filters drop
every clipboard stream. On, each clipboard stream, from the browser or from guacd, is held until it ends, at most
filter.CLIPBOARD_MAX decoded bytes; its use is then recorded as a remote_session.clipboard event with its direction
(to_server or to_browser), size and mimetype, never its content, and it is forwarded whole. A stream past the limit is
dropped and recorded as a failure, reason too_large. A use that cannot be recorded is not forwarded: the session ends
error and closes 1011. Clipboard streams go neither to the recording nor to watchers. guacd's clipboard streams before
the first frame are dropped, as the session has no row to record them against yet.

Drive: the group's switch, as it was at open, for RDP only. On, the session's folder (app.desktop.drive) is made empty
before guacd connects and given to guacd as the desktop's drive; opened's drive says so. It is deleted once guacd's
connection is closed, on every end, a failure before the first frame included. A folder that cannot be made fails
desktop_error.

Tasks of an open session, in one TaskGroup: _to_guacd (the browser's frames), _to_browser (guacd's instructions),
_idle, _recheck, _flush, _tell_watchers, _tell_active and _wait_end, those of app.remote.terminal where they are the
same. Each ends the session by raising _Ended, and the others are cancelled. One lock orders the sends of the tasks.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from app.access.actions import ACCESS_DENIED
from app.access.permissions import Permission
from app.access.servers import record_hidden
from app.audit import Actor, Event, Result, Source, Target, source_of
from app.auth import clock
from app.auth.service import actor_of
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.desktop import guac
from app.desktop.access import first_desktop_refusal
from app.desktop.accounts import account_count, label_of
from app.desktop.certs import CertificateUnavailable, fetch_certificate
from app.desktop.drive import SessionDrive
from app.desktop.filter import (
    CLIPBOARD_MAX,
    MAX_SCREEN,
    BrowserFilter,
    ClipboardHold,
    GuacdFilter,
    Verdict,
    recorded_from_browser,
)
from app.desktop.guac import GuacdConnection, GuacdError, GuacdUnavailable, GuacProtocolError, Instruction, ScreenSize
from app.desktop.models import DesktopAccount
from app.desktop.params import Protocol, connection_params, desktop_port, desktop_protocol
from app.inventory import connection
from app.inventory.models import Server, ServerGroup
from app.remote import live, sessions, verification
from app.remote.actions import REMOTE_SESSION_CLIPBOARD
from app.remote.live import LiveSession
from app.remote.policy import SessionPolicy, clean_reason, policy_of
from app.remote.recording import Recorder
from app.remote.terminal import (
    AUDIT_CLOSE,
    INVALID,
    MAX_REASON,
    NORMAL,
    TOO_LARGE,
    _AuditFailed,
    _close,
    _close_row,
    _Ended,
    _finish,
    _flush,
    _receive,
    _record,
    _recorded,
    _Refused,
    _tell_active,
    _tell_watchers,
    _wait_end,
    idle_seconds,
)
from app.ssh import hostkeys
from app.vault.crypto import VaultError
from app.vault.door import VaultUnavailable, door, reason_of

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTE = "WS /api/ws/desktop"
OPEN_TIMEOUT = 10.0
FIRST_FRAME_TIMEOUT = 30.0
FIRST_FRAME_HOLD = 4_194_304
KEEPALIVE_EVERY = 5.0
RECHECK_EVERY = 30.0
WATCH_EVERY = 1.0
MAX_FRAME = 65_536
MAX_TEXT = 4096
DESKTOP_FLUSH_BYTES = 1_048_576
INVALID_DATA = 1007

# guacd's statuses before the first frame, and after it (see app.desktop.guac).
_BEFORE_FRAME = {0x0301: "sign_in_refused", 0x0303: "sign_in_refused", 0x0202: "unreachable",
                 0x0207: "unreachable", 0x0208: "unreachable"}
_AFTER_FRAME = {0x0209: "session_conflict", 0x020B: "server_closed", 0x0206: "server_closed"}
# The person's instructions that are activity, for the idle timeout, besides clipboard streams.
_ACTIVITY = frozenset({"key", "mouse"})


class OpenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["open"]
    server_id: UUID
    account_id: UUID
    reason: Annotated[str, StringConstraints(max_length=2000)] | None
    width: Annotated[int, Field(ge=64, le=MAX_SCREEN)]
    height: Annotated[int, Field(ge=64, le=MAX_SCREEN)]
    dpi: Annotated[int, Field(ge=48, le=384)]

    @field_validator("reason")
    @classmethod
    def _cleaned(cls, reason: str | None) -> str | None:
        reason = clean_reason(reason)
        if reason is not None and len(reason) > MAX_REASON:
            raise ValueError(f"a reason is at most {MAX_REASON} characters")
        return reason


class _Failed(Exception):
    """The desktop did not open, with this detail: recorded as an attempt and sent as failed."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class _Admitted:
    """What an admitted open connects to."""

    server: Server
    account: DesktopAccount
    protocol: Protocol
    port: int
    policy: SessionPolicy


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


def _account_name(account: DesktopAccount | None, server: Server, asked: OpenIn) -> str:
    """The account an event names: its label when it is the server's, else the id asked for."""
    if account is None or account.server_id != server.id:
        return str(asked.account_id)
    return label_of(account)


async def _admit(signed: SocketSession, asked: OpenIn, websocket: WebSocket, source: Source) -> _Admitted:
    """The server, the account and the group's policy when the person may open this desktop now. Otherwise records
    why, unless the server does not exist, and raises _Refused."""
    async with SessionLocal() as db:
        server = await db.get(Server, asked.server_id)
        if server is None:
            raise _Refused("not_found")
        group = await db.get(ServerGroup, server.server_group_id)
        fresh = await verification.fresh_until(db, signed.session_id, group.id) is not None
        account = await db.get(DesktopAccount, asked.account_id)
        count = (await account_count(db, [server.id])).get(server.id, 0)
    user, access = signed.user, signed.access
    if not access.sees(group.id):
        try:
            await record_hidden(websocket, user, ROUTE, [server.id])
        except Exception:
            logger.exception("Closed a desktop socket, an access.denied event cannot be recorded")
            raise _AuditFailed() from None
        raise _Refused("not_found")
    if not access.allows(Permission.CONNECT_RDP, group.id):
        await _record(
            Event(
                action=ACCESS_DENIED,
                actor=actor_of(user),
                result=Result.FAILURE,
                target=Target(type="server", id=str(server.id), name=server.name),
                context={"server_group_id": str(group.id)},
                result_detail={"required": Permission.CONNECT_RDP.value, "route": ROUTE},
                source=source,
            )
        )
        raise _Refused("forbidden")
    policy = policy_of(group)
    protocol = desktop_protocol(server)
    refusal = first_desktop_refusal(
        server=server,
        protocol=protocol,
        account_count=count,
        account=account,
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
                server,
                user,
                account=_account_name(account, server, asked),
                reason=asked.reason,
                source=source,
                refusal=refusal,
                # A server without a desktop is not a Windows one: it would offer VNC.
                protocol=protocol or "vnc",
                port=None if protocol is None else desktop_port(server, protocol),
            )
        )
        raise _Refused(refusal)
    return _Admitted(server, account, protocol, desktop_port(server, protocol), policy)


async def _check_certificate(signed: SocketSession, admitted: _Admitted, source: Source) -> None:
    """Reads the RDP server's certificate and compares it with the pinned one. Another one flags the server and fails
    host_key_changed; none that can be read fails unreachable."""
    server = admitted.server
    try:
        presented = await fetch_certificate(server.address, admitted.port)
    except CertificateUnavailable:
        raise _Failed("unreachable") from None
    if hostkeys.fingerprint(presented) != hostkeys.fingerprint(server.host_key):
        try:
            await connection.flag_certificate_changed(server, presented, actor=actor_of(signed.user), source=source)
        except Exception:
            logger.exception("Closed a desktop socket, a changed certificate cannot be recorded")
            raise _AuditFailed() from None
        raise _Failed("host_key_changed")


def _new_drive(admitted: _Admitted) -> SessionDrive | None:
    """The session's drive folder, for an RDP desktop of a group with the drive switch on. A folder that cannot be made
    fails desktop_error."""
    if admitted.protocol != "rdp" or not admitted.policy.desktop_drive:
        return None
    try:
        return SessionDrive.create(Path(get_settings().desktop_drive_dir))
    except OSError:
        logger.exception("Could not make a desktop's drive folder")
        raise _Failed("desktop_error") from None


async def _connect(asked: OpenIn, admitted: _Admitted, drive: SessionDrive | None) -> GuacdConnection:
    """guacd's connection to the desktop, signed in with the account's password, which the vault door hands over just
    before the handshake, with the drive folder when there is one."""
    account = admitted.account
    try:
        password = (await door().desktop_password(account.id)).reveal().decode()
    except VaultError as error:
        # An account removed since the admission is a password that cannot be read either.
        reason = reason_of(error)
        raise _Failed("undecryptable" if reason == "not_found" else reason) from None
    size = ScreenSize(asked.width, asked.height, asked.dpi)
    params = connection_params(
        protocol=admitted.protocol,
        server=admitted.server,
        username=account.username,
        domain=account.domain,
        password=password,
        clipboard=admitted.policy.desktop_clipboard,
        drive_path=None if drive is None else str(drive.root),
        size=size,
    )
    settings = get_settings()
    try:
        return await guac.open_connection(
            admitted.protocol, params, size, host=settings.guacd_host, port=settings.guacd_port
        )
    except GuacdUnavailable:
        raise _Failed("guacd_unavailable") from None
    except GuacdError as error:
        raise _Failed(_BEFORE_FRAME.get(error.status, "desktop_error")) from None
    except GuacProtocolError:
        raise _Failed("desktop_error") from None


async def _keep_alive(conn: GuacdConnection) -> None:
    while True:
        await asyncio.sleep(KEEPALIVE_EVERY)
        await conn.write(guac.encode("nop"))


async def _first_frame(conn: GuacdConnection, guacd_filter: GuacdFilter) -> bytes:
    """What guacd sends up to and including the sync that ends the first frame of the remote screen (an img, then a
    sync), as the person may get it. An error first fails as guacd's status says; anything else that ends it fails
    desktop_error, and no frame within FIRST_FRAME_TIMEOUT fails unreachable."""
    held = bytearray()
    drawn = False
    keep_alive = asyncio.create_task(_keep_alive(conn))
    try:
        async with asyncio.timeout(FIRST_FRAME_TIMEOUT):
            while True:
                instruction, raw = await conn.read()
                if instruction.opcode == "error":
                    status = instruction.args[1] if len(instruction.args) > 1 else ""
                    raise _Failed(_BEFORE_FRAME.get(int(status) if status.isdigit() else 0, "desktop_error"))
                if instruction.opcode == "disconnect":
                    raise _Failed("desktop_error")
                # A clipboard stream is dropped: there is no row yet to record its use against.
                if guacd_filter.check(instruction) == Verdict.FORWARD:
                    held += raw
                if len(held) > FIRST_FRAME_HOLD:
                    raise _Failed("desktop_error")
                drawn = drawn or instruction.opcode == "img"
                if drawn and instruction.opcode == "sync":
                    return bytes(held)
    except TimeoutError:
        raise _Failed("unreachable") from None
    except (guac.GuacdClosed, GuacProtocolError):
        raise _Failed("desktop_error") from None
    finally:
        keep_alive.cancel()
        await asyncio.gather(keep_alive, return_exceptions=True)


class _Clipboard:
    """The clipboard streams of one direction, each held until it ends. Its use is then recorded, and the stream's
    bytes returned to forward; a stream past CLIPBOARD_MAX is dropped and recorded as a failure. A use that cannot be
    recorded ends the session error with AUDIT_CLOSE."""

    def __init__(self, direction: Literal["to_server", "to_browser"], facts: sessions.SessionFacts, actor: Actor,
                 source: Source) -> None:
        self._direction = direction
        self._facts = facts
        self._actor = actor
        self._source = source
        self._held: dict[str, ClipboardHold] = {}     # stream index -> the stream held

    async def hold(self, instruction: Instruction, raw: bytes) -> bytes | None:
        """Holds a piece of a clipboard stream the filter said HOLD to. The whole stream's bytes once this piece ends
        it and its use is recorded; else None."""
        stream = instruction.args[0]
        if instruction.opcode == "clipboard":
            mimetype = instruction.args[1] if len(instruction.args) > 1 else ""
            self._held[stream] = ClipboardHold(stream, mimetype, bytearray(raw))
            return None
        held = self._held.get(stream)
        if held is None:                # opened before the first frame, and dropped
            return None
        if instruction.opcode == "end":
            del self._held[stream]
        refused = held.refused
        if not held.add(instruction, raw):
            if not refused and held.size > CLIPBOARD_MAX:
                await self._used(held, Result.FAILURE, {"reason": "too_large"})
            return None
        if instruction.opcode != "end":
            return None
        await self._used(held, Result.SUCCESS, {})
        return bytes(held.raw)

    async def _used(self, held: ClipboardHold, result: Result, extra: dict) -> None:
        detail = {"direction": self._direction, "size": held.size, "mimetype": held.mimetype} | extra
        event = sessions.session_event(
            REMOTE_SESSION_CLIPBOARD, self._facts, self._actor, source=self._source, detail=detail, result=result
        )
        try:
            await _record(event)
        except _AuditFailed:
            raise _Ended("error", AUDIT_CLOSE) from None


async def _to_guacd(
    websocket: WebSocket,
    conn: GuacdConnection,
    recorder: Recorder,
    live_session: LiveSession,
    browser: BrowserFilter,
    clipboard: _Clipboard,
) -> None:
    """Writes to guacd the browser's instructions the filter allows, recording the pointer first, and its clipboard
    streams once they end. A key, a pointer or a clipboard instruction moves the idle clock without touch(), as the
    browser knows. A text message is ignored."""
    parser = guac.Parser()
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
        allowed = bytearray()
        for instruction, raw in instructions:
            verdict = browser.check(instruction)
            if verdict == Verdict.DROP:
                continue
            if verdict == Verdict.HOLD or instruction.opcode in _ACTIVITY:
                live_session.last_active = time.monotonic()
            if verdict == Verdict.HOLD:
                allowed += await clipboard.hold(instruction, raw) or b""
                continue
            if recorded_from_browser(instruction):
                await _recorded(recorder.input(raw))
            allowed += raw
        if allowed:
            try:
                await conn.write(bytes(allowed))
            except guac.GuacdClosed:
                raise _Ended("connection_lost", NORMAL) from None


async def _to_browser(
    websocket: WebSocket,
    conn: GuacdConnection,
    recorder: Recorder,
    guacd_filter: GuacdFilter,
    clipboard: _Clipboard,
    send_lock: asyncio.Lock,
) -> None:
    """Records guacd's instructions the person may get and sends them, awaiting each send; a clipboard stream is sent
    once it ends, and not recorded. An error, a disconnect or the end of guacd's stream ends the session."""
    while True:
        try:
            instruction, raw = await conn.read()
        except guac.GuacdClosed:
            raise _Ended("server_closed", NORMAL) from None
        except GuacProtocolError:
            raise _Ended("connection_lost", NORMAL) from None
        if instruction.opcode == "error":
            status = instruction.args[1] if len(instruction.args) > 1 else ""
            raise _Ended(_AFTER_FRAME.get(int(status) if status.isdigit() else 0, "connection_lost"), NORMAL)
        if instruction.opcode == "disconnect":
            raise _Ended("server_closed", NORMAL)
        verdict = guacd_filter.check(instruction)
        if verdict == Verdict.DROP:
            continue
        if verdict == Verdict.HOLD:
            raw = await clipboard.hold(instruction, raw)
            if raw is None:
                continue
        else:
            await _recorded(recorder.output(raw))
        try:
            async with send_lock:
                await websocket.send_bytes(raw)
        except WebSocketDisconnect:
            raise _Ended("disconnected", None) from None


async def _idle(live_session: LiveSession, idle_after: float) -> None:
    """Ends the session once it was not active for idle_after seconds and no transfer runs. Only the person's key,
    pointer and clipboard instructions (_to_guacd) and drive actions (live_session.touch) are activity."""
    while True:
        await asyncio.sleep(WATCH_EVERY)
        if live_session.transfers_running() == 0 and time.monotonic() - live_session.last_active >= idle_after:
            raise _Ended("idle", NORMAL)


async def _recheck(signed: SocketSession, admitted: _Admitted) -> None:
    """Ends the session once the person signed out, or may no longer open this desktop on the server as it is now: the
    server gone or out of sight, Connect desktop lost, the server's desktop off or of another protocol, the account
    removed or moved, or the RDP certificate flagged."""
    server_id, account_id = admitted.server.id, admitted.account.id
    while True:
        await asyncio.sleep(RECHECK_EVERY)
        fresh = await recheck(signed)
        if fresh is None:
            raise _Ended("signed_out", NOT_SIGNED_IN_CLOSE)
        async with SessionLocal() as db:
            server = await db.get(Server, server_id)
            account = await db.get(DesktopAccount, account_id)
        if server is None or not fresh.access.sees(server.server_group_id):
            raise _Ended("not_found", NORMAL)
        if not fresh.access.allows(Permission.CONNECT_RDP, server.server_group_id):
            raise _Ended("forbidden", NORMAL)
        if desktop_protocol(server) != admitted.protocol:
            raise _Ended("desktop_off", NORMAL)
        if account is None or account.server_id != server.id:
            raise _Ended("account_not_allowed", NORMAL)
        if admitted.protocol == "rdp" and server.host_key_changed_at is not None:
            raise _Ended("host_key_changed", NORMAL)


async def _bridge(
    websocket: WebSocket,
    signed: SocketSession,
    conn: GuacdConnection,
    held: bytes,
    opened: sessions.Opened,
    admitted: _Admitted,
    recorder: Recorder,
    live_session: LiveSession,
    guacd_filter: GuacdFilter,
    source: Source,
) -> _Ended:
    """Tells the browser the desktop opened, records and sends what guacd sent up to the first frame, then moves
    instructions both ways until a task ends the session. The idle timeout and the clipboard switch are the policy's
    at open."""
    policy = admitted.policy
    idle_after = idle_seconds(policy.idle_minutes)
    message = {"type": "opened", "session_id": str(opened.id), "protocol": admitted.protocol,
               "idle_seconds": idle_after, "clipboard": policy.desktop_clipboard, "drive": live_session.drive is not None}
    try:
        await websocket.send_json(message)
    except WebSocketDisconnect:
        return _Ended("disconnected", None)
    try:
        await _recorded(recorder.output(held))
        await websocket.send_bytes(held)
    except WebSocketDisconnect:
        return _Ended("disconnected", None)
    except _Ended as end:
        return end
    ended = _Ended("error", NORMAL)
    send_lock = asyncio.Lock()
    browser = BrowserFilter(clipboard=policy.desktop_clipboard)
    actor = actor_of(signed.user)
    to_server = _Clipboard("to_server", live_session.facts, actor, source)
    to_browser = _Clipboard("to_browser", live_session.facts, actor, source)
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(_to_guacd(websocket, conn, recorder, live_session, browser, to_server))
            group.create_task(_to_browser(websocket, conn, recorder, guacd_filter, to_browser, send_lock))
            group.create_task(_idle(live_session, idle_after))
            group.create_task(_recheck(signed, admitted))
            group.create_task(_flush(recorder))
            group.create_task(_tell_watchers(websocket, live_session, send_lock))
            group.create_task(_tell_active(websocket, live_session, send_lock))
            group.create_task(_wait_end(live_session))
    except* _Ended as ends:
        ended = ends.exceptions[0]
    except* Exception as failed:
        logger.error("Ended a desktop session after an error", exc_info=failed.exceptions[0])
    return ended


async def _attempt_failed(
    websocket: WebSocket, signed: SocketSession, asked: OpenIn, admitted: _Admitted, source: Source, detail: str
) -> None:
    """Records the failed attempt and tells the browser, without a row."""
    event = sessions.attempt_event(
        admitted.server,
        signed.user,
        account=label_of(admitted.account),
        reason=asked.reason,
        source=source,
        refusal=detail,
        protocol=admitted.protocol,
        port=admitted.port,
    )
    try:
        await _record(event)
    except _AuditFailed:
        await _close(websocket, AUDIT_CLOSE)
        return
    await _finish(websocket, {"type": "failed", "detail": detail})


async def _hang_up(conn: GuacdConnection | None, drive: SessionDrive | None) -> None:
    """Closes guacd's connection, then deletes the drive folder guacd wrote in."""
    if conn is not None:
        await conn.close()
    if drive is not None:
        drive.remove()


async def _session(
    websocket: WebSocket, signed: SocketSession, asked: OpenIn, admitted: _Admitted, source: Source
) -> None:
    """Checks the certificate, makes the drive folder, connects through guacd and waits for the first frame; then opens
    the row, its recording and its LiveSession, bridges them, and closes guacd's connection, deletes the drive folder,
    and closes the recording and the row, in that order. A desktop that fails before its first frame leaves no folder
    either."""
    actor = actor_of(signed.user)
    try:
        await websocket.send_json({"type": "accepted"})
    except WebSocketDisconnect:
        return
    conn: GuacdConnection | None = None
    drive: SessionDrive | None = None
    guacd_filter = GuacdFilter(role="person", clipboard=admitted.policy.desktop_clipboard)
    try:
        try:
            if admitted.protocol == "rdp":
                await _check_certificate(signed, admitted, source)
            drive = _new_drive(admitted)
            conn = await _connect(asked, admitted, drive)
            held = await _first_frame(conn, guacd_filter)
        except _Failed as failed:
            await _hang_up(conn, drive)
            await _attempt_failed(websocket, signed, asked, admitted, source, failed.detail)
            return
        except _AuditFailed:
            await _hang_up(conn, drive)
            await _close(websocket, AUDIT_CLOSE)
            return

        server, account = admitted.server, label_of(admitted.account)
        recorder: Recorder | None = None
        live_session: LiveSession | None = None
        try:
            try:
                opened = await sessions.open_session(
                    server, signed.user, account=account, reason=asked.reason, source=source,
                    protocol=admitted.protocol, port=admitted.port,
                )
            except VaultUnavailable:
                await _hang_up(conn, drive)
                await _attempt_failed(websocket, signed, asked, admitted, source, "vault_unavailable")
                return
            except Exception:
                logger.exception("Closed a desktop socket, its session cannot be recorded")
                await _close(websocket, AUDIT_CLOSE)
                return
            max_bytes = get_settings().desktop_recording_max_bytes()
            recorder = Recorder(opened.id, opened.key, max_bytes=max_bytes, cols=asked.width, rows=asked.height,
                                flush_bytes=DESKTOP_FLUSH_BYTES)
            facts = sessions.SessionFacts(
                opened.id, server.id, server.name, server.server_group_id, signed.user.id, signed.user.name,
                admitted.protocol,
            )
            live_session = live.new_live(
                facts, asked.width, asked.height, account=account, auth_session_id=signed.session_id,
                protocol=admitted.protocol, guac_id=conn.connection_id, drive=drive,
            )
            live.register(live_session)
            ended = await _bridge(
                websocket, signed, conn, held, opened, admitted, recorder, live_session, guacd_filter, source
            )
        finally:
            await _hang_up(conn, drive)
    finally:
        # Also when something unexpected ended it; a second removal does nothing.
        if drive is not None:
            drive.remove()

    code = ended.code
    by_name = note = None
    if ended.reason == "terminated":
        by_name, note = live_session.ended_by_name, live_session.end_note
    try:
        seconds = await _close_row(
            opened, ended, recorder, live_session, ended_by_name=by_name, end_note=note, actor=actor, source=source
        )
    except Exception:
        logger.exception("Closed a desktop socket, the end of its session cannot be recorded")
        code = None if code is None else AUDIT_CLOSE
    else:
        if ended.tell:
            message = {"type": "ended", "reason": ended.reason, "duration_seconds": seconds, "note": note}
            try:
                await websocket.send_json(message)
            except WebSocketDisconnect:
                code = None
    if code is not None:
        await _close(websocket, code)


@router.websocket("/ws/desktop")
@signed_in_socket
async def desktop_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """The desktop of a server the person may open one on (see the module's docstring)."""
    source = source_of(websocket, auth_method="password", mfa=True)
    try:
        asked = await _asked(websocket)
        admitted = await _admit(signed, asked, websocket, source)
    except _Refused as refused:
        await _finish(websocket, {"type": "refused", "detail": refused.detail})
        return
    except _AuditFailed:
        await _close(websocket, AUDIT_CLOSE)
        return
    except WebSocketDisconnect:
        return
    await _session(websocket, signed, asked, admitted, source)
