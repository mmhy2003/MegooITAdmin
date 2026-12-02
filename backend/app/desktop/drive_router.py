"""The routes of a live RDP desktop's Shared drive panel, over the session's folder on the drive volume
(app.desktop.drive), which guacd offers inside the desktop.

Every route sits behind require_own_live_desktop: the session is live in this process, it is the caller's and from the
sign-in that opened it, it is an RDP desktop, the caller still holds Connect desktop in the server's group, and the
group's drive switch is on. A refused caller is an access.denied event; an ended session of the caller answers 409
not_live, and a terminal 409 not_a_desktop, with no event. A route that passes the guard counts as activity for the
idle timeout.

A path is the drive's own (SessionDrive.resolve): it stays inside the folder and a link on its way is refused bad_path.
What runs on the desktop writes in the folder too, so a file is opened one folder at a time from the drive's root,
never following a link, rather than by its full path. An upload and a download are drive.uploaded and
drive.downloaded events with the path, the size and the SHA-256 of the bytes that passed; a refusal is a failed event
with its reason. File IO runs in worker threads."""

import asyncio
import errno
import hashlib
import logging
import os
import secrets
import stat
import urllib.parse
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from app.access.deps import FORBIDDEN, NOT_FOUND, deny, load_access
from app.access.permissions import Permission
from app.audit import Event, Result, Source, audited, record, record_alone, source_of
from app.auth.deps import CurrentSession, CurrentUser
from app.auth.models import User
from app.auth.service import actor_of
from app.core.config import get_settings
from app.core.db import DbSession
from app.desktop.drive import SessionDrive
from app.desktop.drive_schemas import DriveEntryOut, DriveFolderOut, DriveUploadOut
from app.inventory.models import Server, ServerGroup
from app.remote import files, live, sessions
from app.remote.actions import DRIVE_DOWNLOADED, DRIVE_UPLOADED
from app.remote.files import BadPath, TooManyTransfers
from app.remote.files_router import FILE_STATUS, OWN_SESSION, DownloadCut
from app.remote.live import LiveSession
from app.remote.models import RemoteSession
from app.remote.policy import policy_of

logger = logging.getLogger(__name__)

router = APIRouter()

CHUNK = 262_144
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# O_NONBLOCK: a FIFO the desktop made must not hang the open; it is refused as not a file.
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
PART_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_MODE = 0o660

# What a refused drive action answers, by its reason: the terminal's, and an error of the volume itself.
DRIVE_STATUS = FILE_STATUS | {"drive_failure": (500, "drive_failure")}


@dataclass(frozen=True)
class OwnDesktop:
    """The caller's own live desktop, as the guard found it."""

    live: LiveSession
    drive: SessionDrive
    user: User
    source: Source


async def require_own_live_desktop(
    session_id: UUID, request: Request, db: DbSession, session: CurrentSession, user: CurrentUser
) -> OwnDesktop:
    """The checks, in this order: live, the caller's and from this sign-in, an RDP desktop, Connect desktop in the
    server's group now, the group's drive switch now, the drive still open."""
    live_session = live.get(session_id)
    if live_session is None:
        query = select(RemoteSession.id).where(RemoteSession.id == session_id, RemoteSession.user_id == user.id)
        if await db.scalar(query) is not None:
            raise HTTPException(409, "not_live")
        await deny(request, user, required=OWN_SESSION, status=404, detail=NOT_FOUND)
    facts = live_session.facts
    if facts.user_id != user.id or live_session.auth_session_id != session.id:
        await deny(request, user, required=OWN_SESSION, status=404, detail=NOT_FOUND)
    if live_session.protocol != "rdp":
        raise HTTPException(409, "not_a_desktop")
    connect_rdp = Permission.CONNECT_RDP.value
    server = None if facts.server_id is None else await db.get(Server, facts.server_id)
    if server is None:
        await deny(request, user, required=connect_rdp, status=404, detail=NOT_FOUND, group_id=facts.group_id)
    group_id = server.server_group_id
    if not (await load_access(db, user)).allows(Permission.CONNECT_RDP, group_id):
        await deny(request, user, required=connect_rdp, status=403, detail=FORBIDDEN, group_id=group_id)
    if not policy_of(await db.get(ServerGroup, group_id)).desktop_drive:
        await deny(request, user, required="desktop_drive", status=403, detail="drive_off", group_id=group_id)
    drive = live_session.drive
    if drive is None or drive.closed:
        raise HTTPException(409, "not_live")
    live_session.touch()
    return OwnDesktop(live_session, drive, user, source_of(request, auth_method="password", mfa=True))


require_own_live_desktop.access_requirement = Permission.CONNECT_RDP.value

OwnDesktopDep = Annotated[OwnDesktop, Depends(require_own_live_desktop)]


def drive_event(
    action: str,
    own: OwnDesktop,
    *,
    path: str,
    size: int | None,
    sha256: str | None,
    failure: str | None = None,
    extra: dict | None = None,
) -> Event:
    """One drive.* event of the desktop, by its person: a failure when `failure` names the reason."""
    detail = {"account": own.live.account, "path": path, "size": size, "sha256": sha256} | (extra or {})
    if failure:
        detail["reason"] = failure
    return sessions.session_event(
        action,
        own.live.facts,
        actor_of(own.user),
        source=own.source,
        detail=detail,
        result=Result.FAILURE if failure else Result.SUCCESS,
    )


async def _refuse(own: OwnDesktop, action: str, reason: str, *, path: str, size: int | None = None) -> NoReturn:
    """Records the refused action as its failure event, alone so the request's rollback keeps it, then answers the
    reason's status."""
    await record_alone(drive_event(action, own, path=path, size=size, sha256=None, failure=reason))
    raise _http(reason)


def _http(reason: str) -> HTTPException:
    status, detail = DRIVE_STATUS[reason]
    return HTTPException(status, detail)


class _Refused(Exception):
    """A drive action refused for `reason`, with the file's size when known."""

    def __init__(self, reason: str, size: int | None = None) -> None:
        super().__init__(reason)
        self.reason, self.size = reason, size


def _reason_of(error: OSError, drive: SessionDrive) -> str:
    """The DRIVE_STATUS reason of an error of the volume. Any error of a drive that closed meanwhile is
    session_ended: its folder is gone."""
    if drive.closed:
        return "session_ended"
    match error:
        case FileNotFoundError() | NotADirectoryError():
            return "no_such_file"
        case FileExistsError():
            return "exists"
        case IsADirectoryError():
            return "not_a_file"
        case OSError(errno=errno.ELOOP):
            # A link put on the way since the path was resolved.
            return "bad_path"
    logger.error("A drive action failed: %s", error)
    return "drive_failure"


def _locate(drive: SessionDrive, raw: str) -> tuple[str, Path]:
    """The clean path and where it is on the volume. BadPath when it is not a path of the drive."""
    clean = files.clean_path(raw)
    return clean, drive.resolve(clean)


def _open_folder(drive: SessionDrive, folder: Path) -> int:
    """A descriptor of the folder, opened one name at a time from the drive's root without following a link: a link
    the desktop puts on the way after resolve() fails with ELOOP or ENOTDIR instead of leading out."""
    fd = os.open(drive.root, FOLDER_FLAGS)
    try:
        for name in folder.relative_to(drive.root).parts:
            inner = os.open(name, FOLDER_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = inner
    except BaseException:
        os.close(fd)
        raise
    return fd


def _kind(mode: int) -> str:
    if stat.S_ISLNK(mode):
        return "link"
    if stat.S_ISDIR(mode):
        return "folder"
    return "file" if stat.S_ISREG(mode) else "other"


def _entries(drive: SessionDrive, folder: Path) -> list[DriveEntryOut]:
    fd = _open_folder(drive, folder)
    try:
        entries = []
        with os.scandir(fd) as found:
            for entry in found:
                info = entry.stat(follow_symlinks=False)
                kind = _kind(info.st_mode)
                entries.append(
                    DriveEntryOut(
                        # A name that is not UTF-8 is shown with replacement characters.
                        name=entry.name.encode("utf-8", "surrogateescape").decode("utf-8", "replace"),
                        kind=kind,
                        size=info.st_size if kind == "file" else None,
                        modified=datetime.fromtimestamp(info.st_mtime, UTC),
                    )
                )
        return entries
    finally:
        os.close(fd)


@router.get("/remote-sessions/{session_id}/drive")
async def list_folder(own: OwnDesktopDep, path: str = Query("/")) -> DriveFolderOut:
    """The folder, folders first, then by name; a link is listed as one, never followed. Not audited: it only
    reads."""
    try:
        clean, folder = _locate(own.drive, path)
        listed = await asyncio.to_thread(_entries, own.drive, folder)
    except BadPath:
        raise _http("bad_path") from None
    except NotADirectoryError:
        raise _http("session_ended" if own.drive.closed else "not_a_folder") from None
    except OSError as error:
        raise _http(_reason_of(error, own.drive)) from None
    listed.sort(key=lambda entry: (entry.kind != "folder", entry.name))
    return DriveFolderOut(
        path=clean, parent=files.parent_of(clean), entries=listed, max_bytes=get_settings().file_transfer_max_bytes()
    )


def _open_file(drive: SessionDrive, target: Path, limit: int) -> tuple[int, int]:
    """A descriptor of the file a download reads, and its size. _Refused when it is not a regular file or is larger
    than `limit`."""
    if target == drive.root:
        raise _Refused("not_a_file")
    folder = _open_folder(drive, target.parent)
    try:
        fd = os.open(target.name, FILE_FLAGS, dir_fd=folder)
    finally:
        os.close(folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _Refused("not_a_file")
        if info.st_size > limit:
            raise _Refused("too_large", info.st_size)
    except BaseException:
        os.close(fd)
        raise
    return fd, info.st_size


class _Download:
    """One download's stream. It holds a transfer slot and the file until it ends, sends exactly the size the file had
    when it opened, and holds the last piece back until the success is recorded, so no complete download exists
    without its event. However it ends, one event is recorded."""

    def __init__(self, own: OwnDesktop, stack: AsyncExitStack, fd: int, path: str, size: int) -> None:
        self.own, self.stack, self.fd, self.path, self.size = own, stack, fd, path, size
        self.sent = 0
        # Why it failed, should it end before its success is recorded: the browser left, unless set otherwise.
        self.reason = "cancelled"
        self.recorded = False
        self._finishing: asyncio.Future | None = None

    async def body(self) -> AsyncIterator[bytes]:
        sha256 = hashlib.sha256()
        held: bytes | None = None
        read = 0
        try:
            while read < self.size:
                try:
                    chunk = await asyncio.to_thread(os.read, self.fd, min(CHUNK, self.size - read))
                except OSError as error:
                    self.reason = _reason_of(error, self.own.drive)
                    raise DownloadCut(self.reason) from error
                if not chunk:
                    self.reason = "shorter"
                    raise DownloadCut(self.reason)
                read += len(chunk)
                sha256.update(chunk)
                self.own.live.touch()
                if held is not None:
                    yield held
                    self.sent += len(held)
                held = chunk
            event = self._event(sha256=sha256.hexdigest())
            # Recorded or not, no failure is due after this: a store that just failed would not take one either.
            self.recorded = True
            try:
                await record_alone(event)
            except Exception:
                logger.exception("Cut a drive download whose event could not be recorded: %s", self.path)
                raise
            yield held or b""
            self.sent += len(held or b"")
        finally:
            # A cancel of this task may come again at every await: the shielded finish runs to its end regardless.
            await asyncio.shield(self.finish())

    def finish(self) -> asyncio.Future:
        """Records the failure when no event was recorded, then lets the slot and the file go. Runs once."""
        if self._finishing is None:
            self._finishing = asyncio.ensure_future(self._finish())
        return self._finishing

    async def _finish(self) -> None:
        try:
            if not self.recorded:
                self.recorded = True
                await record_alone(self._event(failure=self.reason, extra={"bytes_sent": self.sent}))
        except Exception:
            logger.exception("Could not record a failed drive download: %s", self.path)
        finally:
            await self.stack.aclose()

    def _event(self, *, sha256: str | None = None, failure: str | None = None, extra: dict | None = None) -> Event:
        return drive_event(
            DRIVE_DOWNLOADED, self.own, path=self.path, size=self.size, sha256=sha256, failure=failure, extra=extra
        )


class _DownloadResponse(StreamingResponse):
    """Ends its download when the response ends, even one whose stream never started."""

    def __init__(self, download: _Download, headers: dict[str, str]) -> None:
        self._body = download.body()
        self._download = download
        super().__init__(self._body, headers=headers, media_type="application/octet-stream")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._body.aclose()
            await self._download.finish()


@router.get("/remote-sessions/{session_id}/drive/content")
async def download(own: OwnDesktopDep, request: Request, path: str = Query()) -> StreamingResponse:
    """The file as a download, never cached nor sniffed. A request another site made is refused cross_site. A GET
    changes no state: its drive.downloaded event is recorded with record_alone when the stream ends, with the hash of
    the bytes sent, and it declares no audited(). Refusals: bad_path (a link on the way), no_such_file, not_a_file,
    too_large, too_many_transfers."""
    site = request.headers.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        await _refuse(own, DRIVE_DOWNLOADED, "cross_site", path=path)
    stack = AsyncExitStack()
    try:
        try:
            await stack.enter_async_context(own.drive.transfer())
        except TooManyTransfers:
            await _refuse(own, DRIVE_DOWNLOADED, "too_many_transfers", path=path)
        try:
            path, target = _locate(own.drive, path)
            limit = get_settings().file_transfer_max_bytes()
            fd, size = await asyncio.to_thread(_open_file, own.drive, target, limit)
        except BadPath:
            await _refuse(own, DRIVE_DOWNLOADED, "bad_path", path=path)
        except _Refused as refused:
            await _refuse(own, DRIVE_DOWNLOADED, refused.reason, path=path, size=refused.size)
        except OSError as error:
            await _refuse(own, DRIVE_DOWNLOADED, _reason_of(error, own.drive), path=path)
        stack.callback(os.close, fd)
    except BaseException:
        await stack.aclose()
        raise
    headers = {
        "Content-Length": str(size),
        "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(files.name_of(path)),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return _DownloadResponse(_Download(own, stack, fd, path, size), headers)


class _TooLarge(Exception):
    """An upload's body grew past the limit."""


def _existing(folder: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _new_part(folder: int, name: str) -> int:
    fd = os.open(name, PART_FLAGS, FILE_MODE, dir_fd=folder)
    # The mode is masked by the umask; guacd, of the backend's group, reads and writes the file too.
    os.fchmod(fd, FILE_MODE)
    return fd


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _place(folder: int, part: str, name: str, replace: bool) -> None:
    """Gives the complete part the target's name: over a file there with `replace`, else FileExistsError."""
    if replace:
        os.replace(part, name, src_dir_fd=folder, dst_dir_fd=folder)
        return
    # With dir_fd, os.link follows a link by default: a part the desktop swapped for one would link its target.
    os.link(part, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
    os.unlink(part, dir_fd=folder)


@router.put("/remote-sessions/{session_id}/drive/content", dependencies=[audited(DRIVE_UPLOADED)])
async def upload(
    own: OwnDesktopDep, request: Request, db: DbSession, path: str = Query(), replace: bool = Query(False)
) -> DriveUploadOut:
    """The raw body as the file at the path. It is written to a hidden part file beside the target, hashed as it
    passes, and takes the target's name only when complete; a file there is replaced only with `replace`. Refusals,
    each a failed drive.uploaded event: bad_path (also "/", or a link on the way), too_large (a Content-Length or a
    body over the limit), too_many_transfers, exists, not_a_file at the target, no_such_file (no such folder),
    cancelled (the browser left)."""
    # The sign-in lookup may have moved last_seen_at: commit it now, so the body's stream holds neither that row's
    # lock nor a pooled connection idle in transaction. The event is recorded in a transaction of its own at the end.
    await db.commit()
    limit = get_settings().file_transfer_max_bytes()
    try:
        path, target = _locate(own.drive, path)
    except BadPath:
        await _refuse(own, DRIVE_UPLOADED, "bad_path", path=path)
    if target == own.drive.root:
        await _refuse(own, DRIVE_UPLOADED, "bad_path", path=path)
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        await _refuse(own, DRIVE_UPLOADED, "too_large", path=path, size=int(declared))
    try:
        async with own.drive.transfer():
            return await _upload(own, request, db, path, target, replace, limit)
    except TooManyTransfers:
        await _refuse(own, DRIVE_UPLOADED, "too_many_transfers", path=path)


async def _upload(
    own: OwnDesktop, request: Request, db: DbSession, path: str, target: Path, replace: bool, limit: int
) -> DriveUploadOut:
    """The upload's steps once it holds a transfer slot."""
    try:
        folder = await asyncio.to_thread(_open_folder, own.drive, target.parent)
    except OSError as error:
        await _refuse(own, DRIVE_UPLOADED, _reason_of(error, own.drive), path=path)
    try:
        return await _write(own, request, db, folder, path, target.name, replace, limit)
    finally:
        os.close(folder)


async def _write(
    own: OwnDesktop, request: Request, db: DbSession, folder: int, path: str, name: str, replace: bool, limit: int
) -> DriveUploadOut:
    try:
        found = await asyncio.to_thread(_existing, folder, name)
    except OSError as error:
        await _refuse(own, DRIVE_UPLOADED, _reason_of(error, own.drive), path=path)
    if found is not None:
        if stat.S_ISLNK(found.st_mode):
            await _refuse(own, DRIVE_UPLOADED, "bad_path", path=path)
        if not stat.S_ISREG(found.st_mode):
            await _refuse(own, DRIVE_UPLOADED, "not_a_file", path=path)
        if not replace:
            await _refuse(own, DRIVE_UPLOADED, "exists", path=path, size=found.st_size)
    part = files.name_of(files.part_path(path, secrets.token_hex(4)))
    made = False
    size, sha256 = 0, hashlib.sha256()
    try:
        fd = await asyncio.to_thread(_new_part, folder, part)
        made = True
        try:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise _TooLarge()
                if chunk:
                    sha256.update(chunk)
                    await asyncio.to_thread(_write_all, fd, chunk)
                    own.live.touch()
        finally:
            os.close(fd)
        await asyncio.to_thread(_place, folder, part, name, replace)
    except (_TooLarge, ClientDisconnect, OSError) as error:
        if made:
            with suppress(OSError):
                os.unlink(part, dir_fd=folder)
        match error:
            case _TooLarge():
                reason = "too_large"
            case ClientDisconnect():
                reason = "cancelled"
            case _:
                reason = _reason_of(error, own.drive)
        await _refuse(own, DRIVE_UPLOADED, reason, path=path)
    digest = sha256.hexdigest()
    await record(db, drive_event(DRIVE_UPLOADED, own, path=path, size=size, sha256=digest))
    return DriveUploadOut(path=path, size=size, sha256=digest)
