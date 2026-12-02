"""The routes of a live terminal's Files panel, over the SFTP subsystem of the terminal's own connection.

Every route sits behind require_own_live_session: the session is live in this process, it is the caller's and from the
sign-in that opened it, the caller still holds Connect SSH in the server's group, and the group's File transfer is on.
A refused caller is an access.denied event; an ended session of the caller answers 409 not_live, and a desktop
409 not_a_terminal, with no event. A route that passes the guard counts as activity for the idle timeout."""

import asyncio
import hashlib
import logging
import secrets
import urllib.parse
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from app.access.deps import FORBIDDEN, NOT_FOUND, deny, load_access
from app.access.permissions import Permission
from app.audit import Source, audited, record, record_alone, source_of
from app.auth.deps import CurrentSession, CurrentUser
from app.auth.models import User
from app.core.config import get_settings
from app.core.db import DbSession
from app.inventory.models import Server, ServerGroup
from app.remote import files, live
from app.remote.actions import SFTP_DELETED, SFTP_DOWNLOADED, SFTP_EDITED, SFTP_RENAMED, SFTP_UPLOADED
from app.remote.file_events import file_event
from app.remote.file_schemas import (
    DeletedOut,
    DeleteIn,
    DownloadCheckOut,
    EntryOut,
    FolderOut,
    RenamedOut,
    RenameIn,
    TextFileOut,
    TextSavedOut,
    TextSaveIn,
    UploadOut,
)
from app.remote.files import BadPath, HashFailed, SessionEnded, SessionFiles, TooManyTransfers
from app.remote.live import LiveSession
from app.remote.models import RemoteSession
from app.remote.policy import policy_of
from app.ssh import client

logger = logging.getLogger(__name__)

router = APIRouter()

OWN_SESSION = "own_session"

# What a refused file action answers, by its reason; the event holds the reason itself.
FILE_STATUS: dict[str, tuple[int, str]] = {
    "no_such_file": (404, "no_such_file"),
    "permission_denied": (403, "permission_denied"),
    "exists": (409, "exists"),
    "not_empty": (409, "not_empty"),
    "not_a_file": (409, "not_a_file"),
    "is_a_directory": (409, "is_a_directory"),
    "not_a_folder": (409, "not_a_folder"),
    "sftp_failure": (502, "sftp_failure"),
    "sftp_unavailable": (502, "sftp_unavailable"),
    "hash_failed": (502, "hash_failed"),
    "connection_lost": (502, "connection_lost"),
    "session_ended": (409, "not_live"),
    "bad_path": (422, "bad_path"),
    "too_many_transfers": (429, "too_many_transfers"),
    "too_large": (413, "too_large"),
    "not_text": (415, "not_text"),
    "cross_site": (403, "cross_site"),
    # A save of a file that changed on the server since the editor opened it.
    "changed_on_server": (409, "changed_on_server"),
    # An upload whose browser left: nobody reads the answer.
    "cancelled": (400, "cancelled"),
}

# What a file action may raise, each with a reason in FILE_STATUS.
FILE_ERRORS = (BadPath, SessionEnded, TooManyTransfers, HashFailed, client.FileRefused, client.SshFailure)


class DownloadCut(Exception):
    """A download ended before the file's size: the stream is cut, so the browser reports the download failed."""


@dataclass(frozen=True)
class Own:
    """The caller's own live session, as the guard found it."""

    live: LiveSession
    files: SessionFiles
    user: User
    source: Source


async def require_own_live_session(
    session_id: UUID, request: Request, db: DbSession, session: CurrentSession, user: CurrentUser
) -> Own:
    """The checks, in this order: live, the caller's and from this sign-in, a terminal, Connect SSH in the server's
    group now, the group's File transfer now, the files still open."""
    live_session = live.get(session_id)
    if live_session is None:
        query = select(RemoteSession.id).where(RemoteSession.id == session_id, RemoteSession.user_id == user.id)
        if await db.scalar(query) is not None:
            raise HTTPException(409, "not_live")
        await deny(request, user, required=OWN_SESSION, status=404, detail=NOT_FOUND)
    facts = live_session.facts
    if facts.user_id != user.id or live_session.auth_session_id != session.id:
        await deny(request, user, required=OWN_SESSION, status=404, detail=NOT_FOUND)
    if live_session.protocol != "ssh":
        raise HTTPException(409, "not_a_terminal")
    connect_ssh = Permission.CONNECT_SSH.value
    server = None if facts.server_id is None else await db.get(Server, facts.server_id)
    if server is None:
        await deny(request, user, required=connect_ssh, status=404, detail=NOT_FOUND, group_id=facts.group_id)
    group_id = server.server_group_id
    if not (await load_access(db, user)).allows(Permission.CONNECT_SSH, group_id):
        await deny(request, user, required=connect_ssh, status=403, detail=FORBIDDEN, group_id=group_id)
    if not policy_of(await db.get(ServerGroup, group_id)).file_transfer:
        await deny(request, user, required="file_transfer", status=403, detail="file_transfer_off", group_id=group_id)
    session_files = live_session.files
    if session_files is None or session_files.closed:
        raise HTTPException(409, "not_live")
    live_session.touch()
    return Own(live_session, session_files, user, source_of(request, auth_method="password", mfa=True))


require_own_live_session.access_requirement = Permission.CONNECT_SSH.value

OwnSession = Annotated[Own, Depends(require_own_live_session)]


def _reason_of(error: Exception, session_files: SessionFiles) -> str:
    """The FILE_STATUS reason of one of FILE_ERRORS. Any error of a session whose files closed meanwhile is
    session_ended: closing ends the SFTP client, whose calls then fail as a refusal or a broken connection."""
    if session_files.closed:
        return "session_ended"
    match error:
        case client.FileRefused(reason="failure"):
            return "sftp_failure"
        case client.FileRefused():
            return error.reason
        case client.SftpUnavailable():
            return "sftp_unavailable"
        case HashFailed():
            return "hash_failed"
        case BadPath():
            return "bad_path"
        case TooManyTransfers():
            return "too_many_transfers"
        case SessionEnded():
            return "session_ended"
    return "connection_lost"


def _http(reason: str) -> HTTPException:
    status, detail = FILE_STATUS[reason]
    return HTTPException(status, detail)


async def _refuse(
    own: Own,
    action: str,
    reason: str,
    *,
    path: str,
    kind: str | None = None,
    size: int | None = None,
    extra: dict | None = None,
) -> NoReturn:
    """Records the refused action as its failure event, alone so the request's rollback keeps it, then answers the
    reason's status."""
    event = file_event(
        action, own.live, own.user, own.source, path=path, kind=kind, size=size, sha256=None, failure=reason,
        extra=extra,
    )
    await record_alone(event)
    raise _http(reason)


def _time(epoch: int | None) -> datetime | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, UTC)


async def _entry(sftp: client.Sftp, folder: str, entry: client.FileEntry) -> EntryOut:
    try:
        name, broken = entry.name.decode(), False
    except UnicodeDecodeError:
        name, broken = entry.name.decode("utf-8", "replace"), True
    target_kind = None
    if entry.stat.kind == "link" and not broken:
        try:
            target_kind = (await sftp.stat(f"{folder.rstrip('/')}/{name}")).kind
        except client.FileRefused:
            pass
    target = entry.link_target
    return EntryOut(
        name=name,
        kind=entry.stat.kind,
        size=entry.stat.size,
        modified=_time(entry.stat.modified),
        mode=entry.stat.mode,
        link_target=None if target is None else target.decode("utf-8", "replace"),
        target_kind=target_kind,
        broken_name=broken,
    )


@router.get("/remote-sessions/{session_id}/files")
async def list_folder(own: OwnSession, path: str | None = Query(None)) -> FolderOut:
    """The folder, folders first, then by name, at most files.MAX_ENTRIES entries; the home folder without a path.
    Not audited: it only reads."""
    try:
        folder = None if path is None else files.clean_path(path)
        sftp = await own.files.sftp()
        if folder is None:
            folder = await sftp.home()
        entries, truncated = await sftp.list(folder, files.MAX_ENTRIES)
        listed = [await _entry(sftp, folder, entry) for entry in entries]
    except FILE_ERRORS as error:
        raise _http(_reason_of(error, own.files)) from None
    listed.sort(key=lambda entry: (entry.kind != "folder", entry.name))
    return FolderOut(
        path=folder,
        parent=files.parent_of(folder),
        entries=listed,
        truncated=truncated,
        max_bytes=get_settings().file_transfer_max_bytes(),
    )


async def _source(
    own: Own, raw: str, limit: int, extra: dict | None = None
) -> tuple[str, client.Sftp, int, int | None]:
    """The file a download or the editor reads, following links: its clean path, the SFTP client, its size and when it
    was modified. Refuses with a failed sftp.downloaded event what is not a file, is larger than `limit`, or fails."""
    path = raw
    try:
        path = files.clean_path(raw)
        sftp = await own.files.sftp()
        found = await sftp.stat(path)
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_DOWNLOADED, _reason_of(error, own.files), path=path, extra=extra)
    if found.kind != "file":
        reason = "is_a_directory" if found.kind == "folder" else "not_a_file"
        await _refuse(own, SFTP_DOWNLOADED, reason, path=path, kind=found.kind, size=found.size, extra=extra)
    size = found.size or 0
    if size > limit:
        await _refuse(own, SFTP_DOWNLOADED, "too_large", path=path, kind="file", size=size, extra=extra)
    return path, sftp, size, found.modified


@router.get("/remote-sessions/{session_id}/files/check")
async def check_download(own: OwnSession, path: str = Query()) -> DownloadCheckOut:
    """Whether a download of the path can start: a transfer slot is free, and it is a file the account may open, within
    the limit. The panel shows a refusal before the browser starts the download. A GET changes no state: it records
    only a refusal, a sftp.downloaded failure with record_alone, and declares no audited()."""
    if own.files.running >= files.MAX_TRANSFERS:
        await _refuse(own, SFTP_DOWNLOADED, "too_many_transfers", path=path)
    path, sftp, size, _ = await _source(own, path, get_settings().file_transfer_max_bytes())
    # Opening it is what the account may be refused, as for /etc/shadow, which any account may stat.
    try:
        async with sftp.reader(path):
            pass
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_DOWNLOADED, _reason_of(error, own.files), path=path, kind="file", size=size)
    return DownloadCheckOut(path=path, name=files.name_of(path), size=size)


class _Download:
    """One download's stream. It holds a transfer slot and the file's reader until it ends, sends exactly the size the
    file had when it opened, and holds the last piece back until the success is recorded, so no complete download
    exists without its event. However it ends, one event is recorded."""

    def __init__(self, own: Own, stack: AsyncExitStack, reader: client.SftpReader, path: str, size: int) -> None:
        self.own, self.stack, self.reader, self.path, self.size = own, stack, reader, path, size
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
                    chunk = await self.reader.read(min(client.SFTP_CHUNK, self.size - read))
                except FILE_ERRORS as error:
                    self.reason = _reason_of(error, self.own.files)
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
                facts = self.own.live.facts
                logger.exception("Cut a download whose event could not be recorded: %s %s", facts.id, self.path)
                raise
            yield held or b""
            self.sent += len(held or b"")
        finally:
            # A cancel of this task may come again at every await: the shielded finish runs to its end regardless.
            await asyncio.shield(self.finish())

    def finish(self) -> asyncio.Future:
        """Records the failure when no event was recorded, then lets the slot and the reader go. Runs once."""
        if self._finishing is None:
            self._finishing = asyncio.ensure_future(self._finish())
        return self._finishing

    async def _finish(self) -> None:
        try:
            if not self.recorded:
                self.recorded = True
                await record_alone(self._event(failure=self.reason, extra={"bytes_sent": self.sent}))
        except Exception:
            logger.exception("Could not record a failed download: %s %s", self.own.live.facts.id, self.path)
        finally:
            await self.stack.aclose()

    def _event(self, *, sha256: str | None = None, failure: str | None = None, extra: dict | None = None):
        own = self.own
        return file_event(
            SFTP_DOWNLOADED, own.live, own.user, own.source, path=self.path, kind="file", size=self.size,
            sha256=sha256, failure=failure, extra=extra,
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


@router.get("/remote-sessions/{session_id}/files/content")
async def download(own: OwnSession, request: Request, path: str = Query()) -> StreamingResponse:
    """The file as a download, following links, never cached nor sniffed. A request another site made is refused
    cross_site. A GET changes no state: its sftp.downloaded event is recorded with record_alone when the stream ends,
    with the hash of the bytes sent, and it declares no audited(). Refusals: too_many_transfers, too_large and the
    server's."""
    site = request.headers.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        await _refuse(own, SFTP_DOWNLOADED, "cross_site", path=path)
    stack = AsyncExitStack()
    try:
        try:
            await stack.enter_async_context(own.files.transfer())
        except TooManyTransfers:
            await _refuse(own, SFTP_DOWNLOADED, "too_many_transfers", path=path)
        path, sftp, size, _ = await _source(own, path, get_settings().file_transfer_max_bytes())
        try:
            reader = await stack.enter_async_context(sftp.reader(path))
        except FILE_ERRORS as error:
            await _refuse(own, SFTP_DOWNLOADED, _reason_of(error, own.files), path=path, kind="file", size=size)
    except BaseException:
        await stack.aclose()
        raise
    headers = {
        "Content-Length": str(size),
        "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(files.name_of(path)),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return _DownloadResponse(_Download(own, stack, reader, path, size), headers)


@router.get("/remote-sessions/{session_id}/files/text")
async def read_text(own: OwnSession, path: str = Query()) -> TextFileOut:
    """The file for the editor, following links: UTF-8 text up to files.TEXT_MAX bytes, else 413 too_large or 415
    not_text. Its content leaves the server, so it records sftp.downloaded with via "editor". A GET changes no state:
    it records with record_alone and declares no audited()."""
    editor = {"via": "editor"}
    path, sftp, _, modified = await _source(own, path, files.TEXT_MAX, editor)
    data = bytearray()
    try:
        async with sftp.reader(path) as reader:
            while len(data) <= files.TEXT_MAX and (chunk := await reader.read()):
                data += chunk
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_DOWNLOADED, _reason_of(error, own.files), path=path, kind="file", extra=editor)
    size = len(data)
    if size > files.TEXT_MAX:
        await _refuse(own, SFTP_DOWNLOADED, "too_large", path=path, kind="file", size=size, extra=editor)
    text = files.text_of(bytes(data))
    if text is None:
        await _refuse(own, SFTP_DOWNLOADED, "not_text", path=path, kind="file", size=size, extra=editor)
    sha256 = hashlib.sha256(data).hexdigest()
    await record_alone(
        file_event(
            SFTP_DOWNLOADED, own.live, own.user, own.source, path=path, kind="file", size=size, sha256=sha256,
            extra=editor,
        )
    )
    return TextFileOut(path=path, content=text, size=size, sha256=sha256, modified=_time(modified))


class _TooLarge(Exception):
    """An upload's body grew past the limit."""


def _max_bytes() -> int:
    """The largest upload, in bytes."""
    return get_settings().file_transfer_max_bytes()


@router.put("/remote-sessions/{session_id}/files/content", dependencies=[audited(SFTP_UPLOADED)])
async def upload(
    own: OwnSession, request: Request, db: DbSession, path: str = Query(), replace: bool = Query(False)
) -> UploadOut:
    """The raw body as the file at the path. It is written to a hidden part file beside the target, hashed as it
    passes, and takes the target's name only when complete; a file there is replaced only with `replace`, keeping its
    mode, and the event then holds the replaced file's size and hash. Refusals, each a failed sftp.uploaded event:
    bad_path (also "/"), too_large (a Content-Length or a body over the limit), too_many_transfers, exists,
    is_a_directory or not_a_file at the target, cancelled (the browser left), and the server's."""
    # The sign-in lookup may have moved last_seen_at: commit it now, so the body's stream holds neither that row's
    # lock nor a pooled connection idle in transaction. The event is recorded in a transaction of its own at the end.
    await db.commit()
    limit = _max_bytes()
    try:
        target = files.clean_path(path)
    except BadPath:
        await _refuse(own, SFTP_UPLOADED, "bad_path", path=path)
    if target == "/":
        await _refuse(own, SFTP_UPLOADED, "bad_path", path=path)
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        await _refuse(own, SFTP_UPLOADED, "too_large", path=target, kind="file", size=int(declared))
    try:
        async with own.files.transfer():
            return await _upload(own, request, db, target, replace, limit)
    except TooManyTransfers:
        await _refuse(own, SFTP_UPLOADED, "too_many_transfers", path=target, kind="file")


async def _upload(own: Own, request: Request, db: DbSession, target: str, replace: bool, limit: int) -> UploadOut:
    """The upload's steps once it holds a transfer slot."""
    extra: dict = {}
    mode = None
    try:
        sftp = await own.files.sftp()
        try:
            found = await sftp.lstat(target)
        except client.FileRefused as refused:
            if refused.reason != "no_such_file":
                raise
            found = None
        if found is not None:
            if found.kind != "file":
                reason = "is_a_directory" if found.kind == "folder" else "not_a_file"
                await _refuse(own, SFTP_UPLOADED, reason, path=target, kind=found.kind, size=found.size)
            if not replace:
                await _refuse(own, SFTP_UPLOADED, "exists", path=target, kind="file", size=found.size)
            extra["replaced"] = {"size": found.size, "sha256": await own.files.sha256_of(target)}
            mode = found.mode
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_UPLOADED, _reason_of(error, own.files), path=target, kind="file", extra=extra)
    part = files.part_path(target, secrets.token_hex(4))
    made = False
    size, sha256 = 0, hashlib.sha256()
    try:
        async with sftp.writer(part, exclusive=True) as writer:
            made = True
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise _TooLarge()
                sha256.update(chunk)
                await writer.write(chunk)
                own.live.touch()
        if found is not None:
            if mode is not None:
                await sftp.chmod(part, mode)
            await sftp.replace(part, target)
        else:
            await sftp.rename(part, target)
    except (_TooLarge, ClientDisconnect, *FILE_ERRORS) as error:
        if made:
            with suppress(client.FileRefused, client.SshError):
                await sftp.remove(part)
        match error:
            case _TooLarge():
                reason = "too_large"
            case ClientDisconnect():
                reason = "cancelled"
            case _:
                reason = _reason_of(error, own.files)
        await _refuse(own, SFTP_UPLOADED, reason, path=target, kind="file", extra=extra)
    digest = sha256.hexdigest()
    event = file_event(
        SFTP_UPLOADED, own.live, own.user, own.source, path=target, kind="file", size=size, sha256=digest, extra=extra
    )
    await record(db, event)
    return UploadOut(path=target, size=size, sha256=digest)


async def _before(own: Own, sftp: client.Sftp, path: str, size: int | None) -> dict:
    """The size and hash of the file a save replaces. The editor opens at most files.TEXT_MAX bytes, so a larger file
    is hashed on the server rather than read here."""
    data = bytearray()
    async with sftp.reader(path) as reader:
        while len(data) <= files.TEXT_MAX and (chunk := await reader.read()):
            data += chunk
    if len(data) > files.TEXT_MAX:
        return {"size": size, "sha256": await own.files.sha256_of(path)}
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


@router.put("/remote-sessions/{session_id}/files/text", dependencies=[audited(SFTP_EDITED)])
async def save_text(own: OwnSession, db: DbSession, body: TextSaveIn) -> TextSavedOut:
    """The editor's text as the file, following links, written in place so its owner and mode stay. The event holds
    the size and hash before and after. A file whose hash is no longer the one the editor opened is refused
    changed_on_server unless `overwrite`, which the event then says; the same content answers 409 no_change and is
    not recorded. Refusals, each a failed sftp.edited event: bad_path, too_large (over files.TEXT_MAX bytes),
    is_a_directory or not_a_file, changed_on_server, and the server's."""
    path = body.path
    try:
        path = files.clean_path(body.path)
    except BadPath:
        await _refuse(own, SFTP_EDITED, "bad_path", path=path)
    data = body.content.encode()
    if len(data) > files.TEXT_MAX:
        await _refuse(own, SFTP_EDITED, "too_large", path=path, kind="file", size=len(data))
    try:
        sftp = await own.files.sftp()
        found = await sftp.stat(path)
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_EDITED, _reason_of(error, own.files), path=path)
    if found.kind != "file":
        reason = "is_a_directory" if found.kind == "folder" else "not_a_file"
        await _refuse(own, SFTP_EDITED, reason, path=path, kind=found.kind, size=found.size)
    try:
        before = await _before(own, sftp, path, found.size)
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_EDITED, _reason_of(error, own.files), path=path, kind="file", size=found.size)
    extra: dict = {"before": before}
    overwritten = before["sha256"] != body.expected_sha256
    if overwritten and not body.overwrite:
        await _refuse(own, SFTP_EDITED, "changed_on_server", path=path, kind="file", size=len(data), extra=extra)
    sha256 = hashlib.sha256(data).hexdigest()
    if sha256 == before["sha256"]:
        raise HTTPException(409, "no_change")
    if overwritten:
        extra["overwrite"] = True
    try:
        async with sftp.writer(path, exclusive=False) as writer:
            for start in range(0, len(data), client.SFTP_CHUNK):
                await writer.write(data[start : start + client.SFTP_CHUNK])
        modified = (await sftp.stat(path)).modified
    except FILE_ERRORS as error:
        await _refuse(own, SFTP_EDITED, _reason_of(error, own.files), path=path, kind="file", extra=extra)
    event = file_event(
        SFTP_EDITED, own.live, own.user, own.source, path=path, kind="file", size=len(data), sha256=sha256, extra=extra
    )
    await record(db, event)
    return TextSavedOut(path=path, size=len(data), sha256=sha256, modified=_time(modified))


async def _subject(
    own: Own, action: str, path: str, extra: dict
) -> tuple[client.Sftp, client.FileStat, int | None, str | None]:
    """What a rename or a delete acts on, not following links: the SFTP client, its stat, and a file's size and hash,
    taken before the action. A link's target joins `extra`. Refuses with a failed event anything but a file, a folder
    or a link (not_a_file), a file whose hash cannot be computed (hash_failed), and the server's refusals."""
    kind = size = None
    try:
        sftp = await own.files.sftp()
        found = await sftp.lstat(path)
        kind = found.kind
        size = found.size if kind == "file" else None
        if kind == "other":
            await _refuse(own, action, "not_a_file", path=path, kind=kind, extra=extra)
        sha256 = await own.files.sha256_of(path) if kind == "file" else None
        if kind == "link":
            extra["link_target"] = await sftp.readlink(path)
    except FILE_ERRORS as error:
        await _refuse(own, action, _reason_of(error, own.files), path=path, kind=kind, size=size, extra=extra)
    return sftp, found, size, sha256


@router.post("/remote-sessions/{session_id}/files/rename", dependencies=[audited(SFTP_RENAMED)])
async def rename(own: OwnSession, db: DbSession, body: RenameIn) -> RenamedOut:
    """Renames a file, a folder or a link itself, never replacing what the new path holds (409 exists). A file is
    hashed first: no hash, no rename. The event holds the new path, and a link's target. Refusals, each a failed
    sftp.renamed event: bad_path (also "/"), not_a_file, hash_failed, exists and the server's."""
    path, new_path = body.path, body.new_path
    try:
        path, new_path = files.clean_path(body.path), files.clean_path(body.new_path)
    except BadPath:
        await _refuse(own, SFTP_RENAMED, "bad_path", path=path, extra={"new_path": new_path})
    extra: dict = {"new_path": new_path}
    if "/" in (path, new_path):
        await _refuse(own, SFTP_RENAMED, "bad_path", path=path, extra=extra)
    sftp, found, size, sha256 = await _subject(own, SFTP_RENAMED, path, extra)
    try:
        await sftp.rename(path, new_path)
    except FILE_ERRORS as error:
        reason = _reason_of(error, own.files)
        await _refuse(own, SFTP_RENAMED, reason, path=path, kind=found.kind, size=size, extra=extra)
    event = file_event(
        SFTP_RENAMED, own.live, own.user, own.source, path=path, kind=found.kind, size=size, sha256=sha256, extra=extra
    )
    await record(db, event)
    return RenamedOut(path=path, new_path=new_path)


@router.post("/remote-sessions/{session_id}/files/delete", dependencies=[audited(SFTP_DELETED)])
async def delete(own: OwnSession, db: DbSession, body: DeleteIn) -> DeletedOut:
    """Deletes a file, an empty folder or a link itself, never what it leads to. A file is hashed first: no hash, no
    delete. A link's event holds its target. Refusals, each a failed sftp.deleted event: bad_path, not_a_file,
    hash_failed, not_empty and the server's."""
    path = body.path
    try:
        path = files.clean_path(body.path)
    except BadPath:
        await _refuse(own, SFTP_DELETED, "bad_path", path=path)
    extra: dict = {}
    sftp, found, size, sha256 = await _subject(own, SFTP_DELETED, path, extra)
    try:
        if found.kind == "folder":
            await sftp.rmdir(path)
        else:
            await sftp.remove(path)
    except FILE_ERRORS as error:
        reason = _reason_of(error, own.files)
        await _refuse(own, SFTP_DELETED, reason, path=path, kind=found.kind, size=size, extra=extra)
    event = file_event(
        SFTP_DELETED, own.live, own.user, own.source, path=path, kind=found.kind, size=size, sha256=sha256, extra=extra
    )
    await record(db, event)
    return DeletedOut(path=path)
