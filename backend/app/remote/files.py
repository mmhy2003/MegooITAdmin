"""The file side of one live terminal: the SFTP client on the terminal's own connection, started at first use, at most
MAX_TRANSFERS transfers at a time, and a file's SHA-256. Also the pure rules of a path, of an upload's part name and of
what the editor opens as text."""

import asyncio
import hashlib
import posixpath
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.ssh import client

MAX_TRANSFERS = 3
TEXT_MAX = 1_048_576  # bytes the editor opens
MAX_ENTRIES = 5000  # entries of a folder listed
PATH_MAX = 4096  # bytes of a path
PART_SUFFIX = ".megoo-part"
PART_NAME_MAX = 200  # characters of the target's name kept in a part's name


class BadPath(ValueError):
    """Not an absolute path, it holds a NUL, or it is longer than PATH_MAX bytes."""


class SessionEnded(Exception):
    """The session's files are closed."""


class TooManyTransfers(Exception):
    """MAX_TRANSFERS transfers are already running."""


class HashFailed(Exception):
    """Neither the server nor a read of the file gave its SHA-256."""


def clean_path(raw: str) -> str:
    """The absolute path, normalized, so no ".." reaches the server. BadPath when it is not one."""
    if not raw.startswith("/") or "\x00" in raw:
        raise BadPath()
    try:
        size = len(raw.encode())
    except UnicodeEncodeError as error:
        raise BadPath() from error
    if size > PATH_MAX:
        raise BadPath()
    path = posixpath.normpath(raw)
    # POSIX keeps a leading "//" apart; on the servers here it is "/".
    return "/" + path.lstrip("/")


def name_of(path: str) -> str:
    """The last part of a clean path, "" for "/"."""
    return posixpath.basename(path)


def parent_of(path: str) -> str | None:
    """The folder holding a clean path, None for "/"."""
    return None if path == "/" else posixpath.dirname(path)


def part_path(target: str, token: str) -> str:
    """Where an upload to `target` is written until it is complete: a hidden name beside it."""
    parent = (parent_of(target) or "/").rstrip("/")
    return f"{parent}/.{name_of(target)[:PART_NAME_MAX]}.{token}{PART_SUFFIX}"


def text_of(data: bytes) -> str | None:
    """The file as the editor's text. None when it is not UTF-8, holds a NUL, has a lone "\\r" (a textarea would save it
    as another line break), or mixes "\\r\\n" with lone "\\n"."""
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    crlf = text.count("\r\n")
    if crlf != text.count("\r"):
        return None
    if crlf and crlf != text.count("\n"):
        return None
    return text


class SessionFiles:
    """The files of one live terminal, over its connection. The bridge closes it before the connection."""

    def __init__(self, conn: client.Connection) -> None:
        self._conn = conn
        self._sftp: client.Sftp | None = None
        self._lock = asyncio.Lock()
        self.closed = False
        self.running = 0  # transfers in progress

    @property
    def started(self) -> bool:
        """Whether the SFTP client has been started."""
        return self._sftp is not None

    async def sftp(self) -> client.Sftp:
        """The SFTP client, started at the first call. SessionEnded once closed; SftpUnavailable when the server does
        not offer SFTP."""
        async with self._lock:
            if self.closed:
                raise SessionEnded()
            if self._sftp is None:
                self._sftp = await client.sftp(self._conn)
            return self._sftp

    @asynccontextmanager
    async def transfer(self) -> AsyncIterator[None]:
        """Holds one of the MAX_TRANSFERS slots; TooManyTransfers when none is free."""
        if self.running >= MAX_TRANSFERS:
            raise TooManyTransfers()
        self.running += 1
        try:
            yield
        finally:
            self.running -= 1

    async def sha256_of(self, path: str) -> str:
        """The file's SHA-256: sha256sum on the server, else a read of the file within HASH_TIMEOUT seconds.
        HashFailed when neither gives it."""
        if self.closed:
            raise SessionEnded()
        try:
            digest = await client.file_sha256(self._conn, path)
            if digest is not None:
                return digest
            sftp = await self.sftp()
            sha256 = hashlib.sha256()
            async with asyncio.timeout(client.HASH_TIMEOUT):
                async with sftp.reader(path) as reader:
                    while chunk := await reader.read(client.SFTP_CHUNK):
                        sha256.update(chunk)
            return sha256.hexdigest()
        except (client.HashUnavailable, client.FileRefused, TimeoutError) as error:
            raise HashFailed() from error

    async def close(self) -> None:
        """Ends the SFTP client when it was started. Calling it again does nothing."""
        if self.closed:
            return
        self.closed = True
        started, self._sftp = self._sftp, None
        if started is not None:
            await started.close()
