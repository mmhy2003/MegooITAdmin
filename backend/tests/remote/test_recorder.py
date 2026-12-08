import pytest
from auth_helpers import make_group, make_server, make_user
from conftest import owner_session
from remote_helpers import a_source
from sqlalchemy import text

from app.remote import recording, recording_crypto, sessions
from app.remote.recording import (
    END,
    FLUSH_BYTES,
    INPUT,
    MAGIC,
    OUTPUT,
    RESIZE,
    Recorder,
    RecEvent,
    RecordingFailed,
    RecordingLimit,
    decode,
    resize_data,
)


@pytest.fixture
async def setting(clean_auth, vault_door):
    """A session row of a server of the production group, the recording's key and a clock the test moves."""
    user, _ = await make_user()
    group = await make_group("production")
    server = await make_server(group.id, "web-1", address="10.0.0.7", port=2222)
    opened = await sessions.open_session(server, user, account="ops", reason="Deploy 1.4", source=a_source())
    return opened.id, recording_crypto.new_key(), [100.0]


def _recorder(setting, *, max_bytes=1_000_000, cols=80, rows=24):
    session_id, key, clock = setting
    return Recorder(session_id, key, max_bytes=max_bytes, cols=cols, rows=rows, now=lambda: clock[0])


async def _pieces(session_id) -> list[tuple[int, bytes]]:
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT seq, data FROM session_recording_chunks WHERE session_id = :id ORDER BY seq"),
            {"id": session_id},
        )
        return [(row.seq, row.data) for row in rows]


async def _plain(setting) -> list[list[RecEvent]]:
    session_id, key, _ = setting
    return [decode(recording_crypto.open_piece(key, session_id, seq, data)) for seq, data in await _pieces(session_id)]


async def _streamed(setting) -> bytes:
    session_id, key, _ = setting
    return b"".join([part async for part in recording.stream(session_id, key)])


async def test_the_first_event_is_the_open_size(setting):
    recorder = _recorder(setting, cols=132, rows=43)
    await recorder.finish()

    assert await _plain(setting) == [[RecEvent(0, RESIZE, resize_data(132, 43))]]


async def test_it_flushes_at_64_kib(setting):
    recorder = _recorder(setting)
    await recorder.output(b"a" * (FLUSH_BYTES - 100))
    assert await _pieces(setting[0]) == []

    await recorder.output(b"a" * 200)

    [[_, output, more]] = await _plain(setting)
    assert (output.data, more.data) == (b"a" * (FLUSH_BYTES - 100), b"a" * 200)
    assert recorder.data_bytes == FLUSH_BYTES + 100


async def test_flush_bytes_sets_the_size_it_flushes_at(setting):
    session_id, key, clock = setting
    recorder = Recorder(session_id, key, max_bytes=10_000_000, cols=80, rows=24, now=lambda: clock[0],
                        flush_bytes=1_048_576)
    await recorder.output(b"a" * FLUSH_BYTES * 2)
    assert await _pieces(session_id) == []

    await recorder.output(b"a" * 1_048_576)

    assert len(await _pieces(session_id)) == 1


async def test_flush_writes_pending_as_the_next_seq(setting):
    _, _, clock = setting
    recorder = _recorder(setting)
    await recorder.input(b"ls\r")
    await recorder.flush()
    await recorder.flush()
    clock[0] += 1.5
    await recorder.output(b"file\r\n")
    await recorder.flush()

    assert [seq for seq, _ in await _pieces(setting[0])] == [0, 1]
    assert (await _plain(setting))[1] == [RecEvent(1500, OUTPUT, b"file\r\n")]


async def test_the_cap_raises_recording_limit_and_keeps_what_came_before(setting):
    recorder = _recorder(setting, max_bytes=10)
    await recorder.output(b"12345678")

    with pytest.raises(RecordingLimit):
        await recorder.output(b"abc")
    await recorder.finish()

    [[_, kept]] = await _plain(setting)
    assert kept.data == b"12345678"
    assert recorder.data_bytes == 8


async def test_a_failed_write_raises_recording_failed(setting, monkeypatch):
    async def broken(session_id, seq, data):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(recording, "write_piece", broken)
    recorder = _recorder(setting)
    await recorder.input(b"ls\r")

    with pytest.raises(RecordingFailed):
        await recorder.flush()
    assert recorder.stored_bytes == 0
    monkeypatch.undo()
    await recorder.flush()
    [[_, typed]] = await _plain(setting)
    assert typed.data == b"ls\r"


async def test_finish_returns_the_stored_size(setting):
    recorder = _recorder(setting)
    await recorder.output(b"one")
    await recorder.flush()
    await recorder.output(b"two")

    stored = await recorder.finish()

    async with owner_session() as session:
        total = await session.scalar(
            text("SELECT sum(octet_length(data)) FROM session_recording_chunks WHERE session_id = :id"),
            {"id": setting[0]},
        )
    assert stored == total == recorder.stored_bytes
    assert len(await _pieces(setting[0])) == 2


async def test_t_ms_counts_from_the_start_and_is_capped(setting):
    _, _, clock = setting
    recorder = _recorder(setting)
    clock[0] += 0.0429
    await recorder.output(b"a")
    clock[0] += 2**32
    await recorder.output(b"b")
    await recorder.finish()

    [[_, a, b]] = await _plain(setting)
    assert (a.t_ms, b.t_ms) == (42, 2**32 - 1)


async def test_stream_yields_magic_events_and_end_in_order(setting):
    _, _, clock = setting
    recorder = _recorder(setting)
    await recorder.input(b"ls\r")
    clock[0] += 0.25
    await recorder.output(b"a.txt\r\n")
    await recorder.flush()
    clock[0] += 1
    await recorder.resize(100, 30)
    await recorder.output(b"$ ")
    await recorder.flush()
    clock[0] += 3
    await recorder.output(b"bye")
    await recorder.finish()

    streamed = await _streamed(setting)

    assert streamed.startswith(MAGIC)
    assert decode(streamed[len(MAGIC) :]) == [
        RecEvent(0, RESIZE, resize_data(80, 24)),
        RecEvent(0, INPUT, b"ls\r"),
        RecEvent(250, OUTPUT, b"a.txt\r\n"),
        RecEvent(1250, RESIZE, resize_data(100, 30)),
        RecEvent(1250, OUTPUT, b"$ "),
        RecEvent(4250, OUTPUT, b"bye"),
        RecEvent(4250, END, b""),
    ]


async def test_stream_reads_past_one_batch(setting):
    recorder = _recorder(setting)
    parts = [str(n).encode() for n in range(recording.STREAM_BATCH * 2 + 1)]
    for part in parts:
        await recorder.output(part)
        await recorder.flush()

    events = decode((await _streamed(setting))[len(MAGIC) :])

    assert [e.data for e in events if e.kind == OUTPUT] == parts
    assert events[-1].kind == END


async def test_stream_stops_without_end_at_a_damaged_piece(setting):
    recorder = _recorder(setting)
    for part in (b"first", b"second", b"third"):
        await recorder.output(part)
        await recorder.flush()
    async with owner_session() as session:
        await session.execute(
            text("UPDATE session_recording_chunks SET data = :d WHERE session_id = :id AND seq = 1"),
            {"d": b"x" * 40, "id": setting[0]},
        )
        await session.commit()

    events = decode((await _streamed(setting))[len(MAGIC) :])

    assert events == [RecEvent(0, RESIZE, resize_data(80, 24)), RecEvent(0, OUTPUT, b"first")]
