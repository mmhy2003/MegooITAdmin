"""The routes of a live terminal's Files panel, over the SFTP subsystem of the terminal's own connection.

Every route sits behind require_own_live_session: the session is live in this process, it is the caller's and from the
sign-in that opened it, the caller still holds Connect SSH in the server's group, and the group's File transfer is on.
A refused caller is an access.denied event; an ended session of the caller answers 409 not_live with no event. A route
that passes the guard counts as activity for the idle timeout."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from app.access.deps import FORBIDDEN, NOT_FOUND, deny, load_access
from app.access.permissions import Permission
from app.audit import Source, record_alone, source_of
from app.auth.deps import CurrentSession, CurrentUser
from app.auth.models import User
from app.core.config import get_settings
from app.core.db import DbSession
from app.inventory.models import Server, ServerGroup
from app.remote import files, live
from app.remote.file_events import file_event
from app.remote.file_schemas import EntryOut, FolderOut
from app.remote.files import BadPath, HashFailed, SessionEnded, SessionFiles, TooManyTransfers
from app.remote.live import LiveSession
from app.remote.models import RemoteSession
from app.remote.policy import policy_of
from app.ssh import client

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
}

# What a file action may raise, each with a reason in FILE_STATUS.
FILE_ERRORS = (BadPath, SessionEnded, TooManyTransfers, HashFailed, client.FileRefused, client.SshFailure)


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
    """The checks, in this order: live, the caller's and from this sign-in, Connect SSH in the server's group now, the
    group's File transfer now, the files still open."""
    live_session = live.get(session_id)
    if live_session is None:
        query = select(RemoteSession.id).where(RemoteSession.id == session_id, RemoteSession.user_id == user.id)
        if await db.scalar(query) is not None:
            raise HTTPException(409, "not_live")
        await deny(request, user, required=OWN_SESSION, status=404, detail=NOT_FOUND)
    facts = live_session.facts
    if facts.user_id != user.id or live_session.auth_session_id != session.id:
        await deny(request, user, required=OWN_SESSION, status=404, detail=NOT_FOUND)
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
    """The FILE_STATUS reason of one of FILE_ERRORS. A broken connection of a session that ended is session_ended."""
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
    return "session_ended" if session_files.closed else "connection_lost"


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
