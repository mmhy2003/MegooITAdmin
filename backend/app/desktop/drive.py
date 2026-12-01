"""The shared drive of one RDP desktop: a folder of its own under DESKTOP_DRIVE_DIR, a volume guacd mounts too, made
empty when the desktop opens and deleted when it ends. guacd offers it inside the desktop as the drive MegooITAdmin;
files enter and leave the platform only through the Shared drive panel's routes, at most MAX_TRANSFERS at a time. A
path is the drive's own, absolute and normalized as app.remote.files.clean_path makes it, and never passes a link:
what runs on the desktop may write links in the folder, and the backend must not follow one out of it. Leftovers of a
backend that stopped are removed at start-up (sweep_leftovers)."""

import logging
import secrets
import shutil
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from app.remote.files import BadPath, TooManyTransfers, clean_path

logger = logging.getLogger(__name__)

MAX_TRANSFERS = 3
FOLDER_MODE = 0o770


class SessionDrive:
    """The folder of one desktop session. The bridge removes it once guacd's connection is closed."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.running = 0  # transfers in progress
        self.closed = False

    @classmethod
    def create(cls, base: Path) -> "SessionDrive":
        """A new empty folder under base, which must exist. OSError when it cannot be made."""
        root = base / secrets.token_hex(16)
        root.mkdir(mode=FOLDER_MODE)
        # mkdir's mode is masked by the umask; guacd, of the backend's group, writes in it too.
        root.chmod(FOLDER_MODE)
        return cls(root)

    def resolve(self, raw: str) -> Path:
        """Where the drive's path `raw` is on the volume. BadPath when it is not a clean_path one, or when a part of it
        that exists, the last one included, is a link."""
        path = clean_path(raw)
        resolved = self.root / path.lstrip("/")
        if not resolved.is_relative_to(self.root):
            raise BadPath()
        part = self.root
        for name in resolved.relative_to(self.root).parts:
            part = part / name
            try:
                mode = part.lstat().st_mode
            except FileNotFoundError:
                break
            if stat.S_ISLNK(mode):
                raise BadPath()
        return resolved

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

    def remove(self) -> None:
        """Closes the drive and deletes its folder with what is in it. A second call does nothing more."""
        self.closed = True
        _delete(self.root)


def sweep_leftovers(base: Path) -> int:
    """Removes every entry under base, the folders of desktops a backend that stopped left behind; how many. A missing
    base has none."""
    try:
        entries = list(base.iterdir())
    except FileNotFoundError:
        return 0
    for entry in entries:
        _delete(entry)
    return len(entries)


def _delete(path: Path) -> None:
    """Deletes a file, a link or a folder with what is in it, even a folder the desktop made read-only. What cannot be
    deleted is logged."""

    def retry(function, failed: str, error: BaseException) -> None:
        # A folder without write permission keeps its entries: open it up and try once more.
        parent = Path(failed).parent
        try:
            if parent.is_relative_to(path) and not parent.is_symlink():
                parent.chmod(FOLDER_MODE)
            function(failed)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Could not delete %s of a drive folder", failed, exc_info=error)

    if path.is_symlink() or not path.is_dir():
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not delete %s of the drive volume", path, exc_info=True)
        return
    shutil.rmtree(path, onexc=retry)
