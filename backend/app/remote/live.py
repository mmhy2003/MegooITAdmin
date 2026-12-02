"""The live sessions of this process, terminals and desktops. It holds this process's live sessions only, as the one
backend runs them: watching and ending a session work inside that process, with no Valkey. Each live session keeps the
last TAIL_BYTES of its output for a new watcher, feeds its watchers what the server prints, and takes an Owner's request
to end. A watcher that falls more than WATCHER_QUEUE_BYTES behind is dropped. It also holds the session's file side, its
account and the sign-in that opened it, a desktop's guacd connection and drive folder, and when it was last active:
typing, or a file action, which touch() tells the bridge about. Nothing here awaits but Watcher.next."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from app.remote.sessions import SessionFacts

if TYPE_CHECKING:
    from app.desktop.drive import SessionDrive
    from app.remote.files import SessionFiles

TAIL_BYTES = 262_144
WATCHER_QUEUE_BYTES = 1_048_576
MAX_WATCHERS = 5
TOO_SLOW = "too_slow"


class TooManyWatchers(Exception):
    """The session already has MAX_WATCHERS watchers."""


class Watcher:
    """One watcher's queue: ("data", bytes), ("resize", (cols, rows)) and, last, ("ended", reason)."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.queued_bytes = 0
        self.dropped = False

    def push(self, item: tuple) -> bool:
        """Queue an item; False once the watcher is dropped, for having fallen WATCHER_QUEUE_BYTES behind."""
        if self.dropped:
            return False
        kind, value = item
        if kind == "data":
            if self.queued_bytes + len(value) > WATCHER_QUEUE_BYTES:
                self.dropped = True
                self.queue.put_nowait(("ended", TOO_SLOW))
                return False
            self.queued_bytes += len(value)
        self.queue.put_nowait(item)
        return True

    async def next(self) -> tuple:
        item = await self.queue.get()
        if item[0] == "data":
            self.queued_bytes -= len(item[1])
        return item


@dataclass(eq=False)
class LiveSession:
    facts: SessionFacts
    cols: int
    rows: int
    tail: bytearray = field(default_factory=bytearray)
    watchers: set[Watcher] = field(default_factory=set)
    watchers_changed: asyncio.Event = field(default_factory=asyncio.Event)
    end_requested: asyncio.Event = field(default_factory=asyncio.Event)
    ended_by_name: str | None = None
    end_note: str | None = None
    # Set once the session's row is closed.
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    account: str = ""
    # The browser sign-in (AuthSession) that opened the terminal.
    auth_session_id: UUID | None = None
    files: "SessionFiles | None" = None
    # When the person last typed or acted on a file, on the monotonic clock.
    last_active: float = field(default_factory=time.monotonic)
    # Set by touch(): a file action the browser is not told about yet.
    activity: asyncio.Event = field(default_factory=asyncio.Event)
    protocol: str = "ssh"
    # A desktop's guacd connection id, which a watcher joins.
    guac_id: str | None = None
    drive: "SessionDrive | None" = None

    def touch(self) -> None:
        """A file action: moves the idle clock and wakes the task that tells the browser."""
        self.last_active = time.monotonic()
        self.activity.set()

    def transfers_running(self) -> int:
        side = self.files if self.files is not None else self.drive
        return 0 if side is None else side.running

    def output(self, data: bytes) -> None:
        self.tail += data
        del self.tail[:-TAIL_BYTES]
        self._push(("data", data))

    def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = cols, rows
        self._push(("resize", (cols, rows)))

    def add_watcher(self) -> Watcher:
        if len(self.watchers) >= MAX_WATCHERS:
            raise TooManyWatchers
        watcher = Watcher()
        self.watchers.add(watcher)
        self.watchers_changed.set()
        return watcher

    def remove_watcher(self, watcher: Watcher) -> None:
        if watcher in self.watchers:
            self.watchers.discard(watcher)
            self.watchers_changed.set()

    def request_end(self, by_name: str, note: str | None) -> None:
        self.ended_by_name, self.end_note = by_name, note
        self.end_requested.set()

    def end(self, reason: str) -> None:
        """Tell every watcher why the session ended, past the byte limit, and let them go."""
        for watcher in self.watchers:
            watcher.queue.put_nowait(("ended", reason))
        self.watchers.clear()

    def _push(self, item: tuple) -> None:
        slow = [watcher for watcher in self.watchers if not watcher.push(item)]
        if slow:
            self.watchers.difference_update(slow)
            self.watchers_changed.set()


_live: dict[UUID, LiveSession] = {}


def new_live(
    facts: SessionFacts,
    cols: int,
    rows: int,
    *,
    account: str = "",
    auth_session_id: UUID | None = None,
    files: "SessionFiles | None" = None,
    protocol: str = "ssh",
    guac_id: str | None = None,
    drive: "SessionDrive | None" = None,
) -> LiveSession:
    return LiveSession(
        facts=facts,
        cols=cols,
        rows=rows,
        account=account,
        auth_session_id=auth_session_id,
        files=files,
        protocol=protocol,
        guac_id=guac_id,
        drive=drive,
    )


def register(live: LiveSession) -> None:
    _live[live.facts.id] = live


def unregister(session_id: UUID) -> None:
    _live.pop(session_id, None)


def get(session_id: UUID) -> LiveSession | None:
    return _live.get(session_id)
