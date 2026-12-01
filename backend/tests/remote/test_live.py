import uuid

import pytest

from app.remote import live
from app.remote.live import MAX_WATCHERS, TAIL_BYTES, WATCHER_QUEUE_BYTES, TooManyWatchers
from app.remote.sessions import SessionFacts


def _facts() -> SessionFacts:
    return SessionFacts(
        id=uuid.uuid4(), server_id=uuid.uuid4(), server_name="web-1", group_id=uuid.uuid4(),
        user_id=uuid.uuid4(), user_name="Ada",
    )


def _drain(watcher) -> list[tuple]:
    items = []
    while not watcher.queue.empty():
        items.append(watcher.queue.get_nowait())
    return items


async def test_the_tail_keeps_the_last_256_kib():
    session = live.new_live(_facts(), 80, 24)
    session.output(b"a" * TAIL_BYTES)
    session.output(b"b" * 1000)

    assert len(session.tail) == TAIL_BYTES
    assert bytes(session.tail) == b"a" * (TAIL_BYTES - 1000) + b"b" * 1000


async def test_a_watcher_gets_output_and_resizes_in_order():
    session = live.new_live(_facts(), 80, 24)
    watcher = session.add_watcher()

    session.output(b"hello")
    session.resize(120, 40)
    session.output(b"world")

    assert [await watcher.next() for _ in range(3)] == [("data", b"hello"), ("resize", (120, 40)), ("data", b"world")]
    assert (session.cols, session.rows) == (120, 40)
    assert watcher.queued_bytes == 0


async def test_a_slow_watcher_is_dropped_with_too_slow_and_the_others_go_on():
    session = live.new_live(_facts(), 80, 24)
    fast, slow = session.add_watcher(), session.add_watcher()
    piece = b"x" * 65_536
    received = 0

    for _ in range(24):  # 1.5 MiB
        session.output(piece)
        while not fast.queue.empty():
            kind, data = await fast.next()
            assert kind == "data"
            received += len(data)

    assert received == 24 * len(piece)
    items = _drain(slow)
    assert items[-1] == ("ended", "too_slow")
    assert sum(len(data) for kind, data in items if kind == "data") <= WATCHER_QUEUE_BYTES
    assert slow.dropped
    assert slow.push(("data", b"more")) is False
    assert session.watchers == {fast}
    assert session.watchers_changed.is_set()


async def test_the_sixth_watcher_is_refused():
    session = live.new_live(_facts(), 80, 24)
    for _ in range(MAX_WATCHERS):
        session.add_watcher()

    with pytest.raises(TooManyWatchers):
        session.add_watcher()
    assert len(session.watchers) == MAX_WATCHERS


async def test_adding_and_removing_sets_watchers_changed():
    session = live.new_live(_facts(), 80, 24)
    assert not session.watchers_changed.is_set()

    watcher = session.add_watcher()
    assert session.watchers_changed.is_set()

    session.watchers_changed.clear()
    session.remove_watcher(watcher)
    assert session.watchers_changed.is_set()
    assert session.watchers == set()

    session.watchers_changed.clear()
    session.remove_watcher(watcher)
    assert not session.watchers_changed.is_set()


async def test_end_tells_every_watcher_the_reason():
    session = live.new_live(_facts(), 80, 24)
    first, second = session.add_watcher(), session.add_watcher()
    session.output(b"z" * WATCHER_QUEUE_BYTES)

    session.end("terminated")

    assert _drain(first)[-1] == ("ended", "terminated")
    assert _drain(second)[-1] == ("ended", "terminated")
    assert session.watchers == set()


async def test_request_end_sets_the_event_with_name_and_note():
    session = live.new_live(_facts(), 80, 24)
    assert not session.end_requested.is_set()

    session.request_end("Grace", "Left a root shell open")

    assert session.end_requested.is_set()
    assert (session.ended_by_name, session.end_note) == ("Grace", "Left a root shell open")


async def test_the_registry_registers_gets_and_unregisters():
    session = live.new_live(_facts(), 80, 24)
    assert live.get(session.facts.id) is None

    live.register(session)
    try:
        assert live.get(session.facts.id) is session
    finally:
        live.unregister(session.facts.id)

    assert live.get(session.facts.id) is None
    live.unregister(session.facts.id)  # a second time is harmless


async def test_touch_moves_the_clock_and_sets_activity():
    session = live.new_live(_facts(), 80, 24, account="ops")
    session.last_active -= 60
    before = session.last_active
    assert not session.activity.is_set()

    session.touch()

    assert session.last_active > before + 59
    assert session.activity.is_set()
    assert session.account == "ops"


async def test_transfers_running_is_0_without_files():
    session = live.new_live(_facts(), 80, 24)

    assert session.files is None and session.auth_session_id is None
    assert session.transfers_running() == 0


class _Drive:
    running = 2


async def test_a_desktops_transfers_are_its_drives():
    session = live.new_live(_facts(), 80, 24, protocol="rdp", guac_id="$abc", drive=_Drive())

    assert (session.protocol, session.guac_id) == ("rdp", "$abc")
    assert session.transfers_running() == 2


async def test_a_terminal_is_ssh_with_no_drive():
    session = live.new_live(_facts(), 80, 24)

    assert (session.protocol, session.guac_id, session.drive) == ("ssh", None, None)
    assert session.transfers_running() == 0
