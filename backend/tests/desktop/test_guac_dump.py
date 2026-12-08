"""A desktop's recording read back as a plain Guacamole dump."""

import pytest
from auth_helpers import make_group, make_server, make_user
from conftest import owner_session
from remote_helpers import a_source
from sqlalchemy import text

from app.desktop.guac import MARKER
from app.remote import recording, recording_crypto, sessions
from app.remote.recording import Recorder

SIZE = b"4.size,1.0,4.1280,3.720;"
SYNC = b"4.sync,3.100;"
MOUSE = b"5.mouse,2.10,2.20,1.1;"
DRAW = b"4.rect,1.0,1.0,1.0,2.10,2.10;"


@pytest.fixture
async def desktop(clean_auth, vault_door):
    """The row of an RDP desktop of a Windows server, and its recording's key."""
    user, _ = await make_user()
    group = await make_group("production")
    server = await make_server(group.id, "win-01", address="10.0.0.5", port=3389)
    opened = await sessions.open_session(server, user, account="Administrator", reason=None, source=a_source(),
                                         protocol="rdp")
    return opened.id, opened.key


async def _record(desktop) -> int:
    """Four pieces: the server's size, the person's mouse, a sync, then a drawing. Returns the bytes stored, as the
    row's recording_bytes holds them."""
    session_id, key = desktop
    recorder = Recorder(session_id, key, max_bytes=1_000_000, cols=1280, rows=720, flush_bytes=1)
    await recorder.output(SIZE)
    await recorder.input(MOUSE)
    await recorder.flush()
    await recorder.output(SYNC)
    await recorder.output(DRAW)
    return await recorder.finish()


async def _dump(session_id, key, recording_bytes: int | None) -> bytes:
    return b"".join([part async for part in recording.guac_stream(session_id, key, recording_bytes)])


async def _seqs(session_id) -> list[int]:
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT seq FROM session_recording_chunks WHERE session_id = :id ORDER BY seq"), {"id": session_id}
        )
        return [row.seq for row in rows]


async def test_it_yields_the_instructions_in_order_then_the_marker(desktop):
    stored = await _record(desktop)
    assert await _seqs(desktop[0]) == [0, 1, 2, 3]

    assert await _dump(*desktop, stored) == SIZE + MOUSE + SYNC + DRAW + MARKER


async def test_it_reads_past_one_batch(desktop):
    session_id, key = desktop
    recorder = Recorder(session_id, key, max_bytes=1_000_000, cols=1280, rows=720, flush_bytes=1)
    parts = [f"4.sync,{len(str(n))}.{n};".encode() for n in range(recording.STREAM_BATCH * 2 + 1)]
    for part in parts:
        await recorder.output(part)

    assert await _dump(session_id, key, await recorder.finish()) == b"".join(parts) + MARKER


async def test_a_deleted_middle_piece_ends_it_without_the_marker(desktop):
    stored = await _record(desktop)
    async with owner_session() as session:
        await session.execute(
            text("DELETE FROM session_recording_chunks WHERE session_id = :id AND seq = 1"), {"id": desktop[0]}
        )
        await session.commit()

    assert await _dump(*desktop, stored) == SIZE


async def test_a_corrupted_piece_ends_it_without_the_marker(desktop):
    stored = await _record(desktop)
    async with owner_session() as session:
        await session.execute(
            text("UPDATE session_recording_chunks SET data = :d WHERE session_id = :id AND seq = 1"),
            {"d": b"x" * 40, "id": desktop[0]},
        )
        await session.commit()

    assert await _dump(*desktop, stored) == SIZE


async def test_a_piece_that_does_not_decode_ends_it_without_the_marker(desktop):
    stored = await _record(desktop)
    session_id, key = desktop
    async with owner_session() as session:
        await session.execute(
            text("UPDATE session_recording_chunks SET data = :d WHERE session_id = :id AND seq = 1"),
            {"d": recording_crypto.seal_piece(key, session_id, 1, b"\x00not an event"), "id": session_id},
        )
        await session.commit()

    assert await _dump(*desktop, stored) == SIZE


async def test_a_missing_first_piece_gives_nothing(desktop):
    stored = await _record(desktop)
    async with owner_session() as session:
        await session.execute(
            text("DELETE FROM session_recording_chunks WHERE session_id = :id AND seq = 0"), {"id": desktop[0]}
        )
        await session.commit()

    assert await _dump(*desktop, stored) == b""


async def test_a_wrong_key_gives_nothing(desktop):
    stored = await _record(desktop)

    assert await _dump(desktop[0], recording_crypto.new_key(), stored) == b""


async def test_a_missing_last_piece_ends_it_without_the_marker(desktop):
    """Nothing comes after the last piece to show a gap: the row's size tells the recording is short."""
    stored = await _record(desktop)
    async with owner_session() as session:
        await session.execute(
            text("DELETE FROM session_recording_chunks WHERE session_id = :id AND seq = 3"), {"id": desktop[0]}
        )
        await session.commit()

    assert await _dump(*desktop, stored) == SIZE + MOUSE + SYNC


async def test_pieces_with_no_size_on_the_row_end_it_without_the_marker(desktop):
    """The last piece could not be written when the session closed: the row has no size."""
    await _record(desktop)

    assert await _dump(*desktop, None) == SIZE + MOUSE + SYNC + DRAW


async def test_no_pieces_and_no_size_is_a_whole_empty_recording(desktop):
    assert await _dump(*desktop, None) == MARKER
