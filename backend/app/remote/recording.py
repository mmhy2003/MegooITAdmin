"""The recording of a terminal session: what the server printed, what was typed and each change of size.

An event is its kind (1 byte), its time in whole milliseconds since the recording started (4 bytes) and the length of
its data (4 bytes), all big-endian, then the data. The Recorder buffers encoded events and writes them as the next
piece of the recording, sealed with recording_crypto, every FLUSH_EVERY seconds (the caller's timer) or once
FLUSH_BYTES are pending; an event never spans two pieces. The first event of a recording is the terminal's size at
open. stream() reads the pieces back in order as one replay stream: MAGIC, the events, then an END event.

A desktop records the Guacamole instructions it carries as OUTPUT (from guacd) and INPUT (the person's pointer)
events, in larger pieces (flush_bytes). guac_stream() reads them back as a plain Guacamole dump: the instructions in
order, then guac.MARKER once the whole recording was read.
"""

import asyncio
import struct
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from app.core.db import SessionLocal
from app.desktop import guac
from app.remote.models import RecordingChunk
from app.remote.recording_crypto import RecordingUndecryptable, open_piece, seal_piece

OUTPUT, INPUT, RESIZE, END = 0x6F, 0x69, 0x72, 0x65
MAGIC = b"MRC1"
FLUSH_BYTES = 65_536
FLUSH_EVERY = 2.0
STREAM_BATCH = 16  # pieces read per query while streaming

_HEADER = struct.Struct(">BII")
_KINDS = frozenset({OUTPUT, INPUT, RESIZE, END})
_MAX_T = 2**32 - 1


@dataclass(frozen=True)
class RecEvent:
    t_ms: int
    kind: int
    data: bytes


def encode(event: RecEvent) -> bytes:
    return _HEADER.pack(event.kind, event.t_ms, len(event.data)) + event.data


def decode(buf: bytes) -> list[RecEvent]:
    events, at = [], 0
    while at < len(buf):
        if len(buf) - at < _HEADER.size:
            raise ValueError("truncated event header")
        kind, t_ms, size = _HEADER.unpack_from(buf, at)
        if kind not in _KINDS:
            raise ValueError(f"unknown event kind {kind:#x}")
        at += _HEADER.size
        if len(buf) - at < size:
            raise ValueError("truncated event data")
        events.append(RecEvent(t_ms, kind, bytes(buf[at : at + size])))
        at += size
    return events


def resize_data(cols: int, rows: int) -> bytes:
    return struct.pack(">HH", cols, rows)


class RecordingFailed(Exception):
    """A piece of the recording could not be written."""


class RecordingLimit(Exception):
    """The session passed its cap of recorded terminal data."""


async def write_piece(session_id: UUID, seq: int, data: bytes) -> None:
    async with SessionLocal() as db:
        db.add(RecordingChunk(session_id=session_id, seq=seq, data=data))
        await db.commit()


class Recorder:
    """Records one session. output() and input() refuse, with RecordingLimit, data past max_bytes; a piece that cannot
    be written raises RecordingFailed and stays pending."""

    def __init__(
        self,
        session_id: UUID,
        key: bytes,
        *,
        max_bytes: int,
        cols: int,
        rows: int,
        now: Callable[[], float] = time.monotonic,
        flush_bytes: int = FLUSH_BYTES,
    ) -> None:
        self._session_id = session_id
        self._flush_bytes = flush_bytes
        self._key = key
        self._max_bytes = max_bytes
        self._now = now
        self._start = now()
        self._pending = bytearray()
        self._seq = 0
        self._lock = asyncio.Lock()
        self.data_bytes = 0
        self.stored_bytes = 0
        self._add(RESIZE, resize_data(cols, rows))

    def _add(self, kind: int, data: bytes) -> None:
        t_ms = min(int((self._now() - self._start) * 1000), _MAX_T)
        self._pending += encode(RecEvent(t_ms, kind, data))

    async def _record(self, kind: int, data: bytes) -> None:
        if self.data_bytes + len(data) > self._max_bytes:
            raise RecordingLimit
        self.data_bytes += len(data)
        self._add(kind, data)
        if len(self._pending) >= self._flush_bytes:
            await self.flush()

    async def output(self, data: bytes) -> None:
        await self._record(OUTPUT, data)

    async def input(self, data: bytes) -> None:
        await self._record(INPUT, data)

    async def resize(self, cols: int, rows: int) -> None:
        self._add(RESIZE, resize_data(cols, rows))

    async def flush(self) -> None:
        async with self._lock:
            if not self._pending:
                return
            # Events added while the piece is written stay pending for the next one.
            size = len(self._pending)
            try:
                sealed = seal_piece(self._key, self._session_id, self._seq, bytes(self._pending[:size]))
                await write_piece(self._session_id, self._seq, sealed)
            except Exception as exc:
                raise RecordingFailed from exc
            del self._pending[:size]
            self._seq += 1
            self.stored_bytes += len(sealed)

    async def finish(self) -> int:
        await self.flush()
        return self.stored_bytes


async def _pieces(session_id: UUID) -> AsyncIterator[tuple[int, bytes]]:
    """The sealed pieces of a recording in seq order, STREAM_BATCH per query."""
    last = -1
    while True:
        async with SessionLocal() as db:
            rows = (
                await db.execute(
                    select(RecordingChunk.seq, RecordingChunk.data)
                    .where(RecordingChunk.session_id == session_id, RecordingChunk.seq > last)
                    .order_by(RecordingChunk.seq)
                    .limit(STREAM_BATCH)
                )
            ).all()
        for seq, data in rows:
            last = seq
            yield seq, data
        if len(rows) < STREAM_BATCH:
            return


async def stream(session_id: UUID, key: bytes) -> AsyncIterator[bytes]:
    """The replay stream of a recording, under its unwrapped key. A piece that does not open ends it without END."""
    yield MAGIC
    last_t = 0
    async for seq, data in _pieces(session_id):
        try:
            plain = open_piece(key, session_id, seq, data)
        except RecordingUndecryptable:
            return
        events = decode(plain)
        if events:
            last_t = events[-1].t_ms
        yield plain
    yield encode(RecEvent(last_t, END, b""))


async def guac_stream(session_id: UUID, key: bytes, recording_bytes: int | None) -> AsyncIterator[bytes]:
    """A desktop's recording replays as a plain Guacamole dump: the data of its OUTPUT and INPUT events in order (a
    RESIZE is not an instruction), then guac.MARKER. A missing piece (the first is seq 0), a piece that does not open
    or one that does not decode ends it without the marker, so a player can tell a damaged recording from a whole
    one. So do pieces that do not add up to the row's recording_bytes, which tell a missing last piece; None (the last
    piece was not written) counts as no pieces."""
    expected = 0
    stored = 0
    async for seq, data in _pieces(session_id):
        if seq != expected:
            return
        try:
            events = decode(open_piece(key, session_id, seq, data))
        except (RecordingUndecryptable, ValueError):
            return
        yield b"".join(event.data for event in events if event.kind in (OUTPUT, INPUT))
        expected += 1
        stored += len(data)
    if stored == (recording_bytes or 0):
        yield guac.MARKER
