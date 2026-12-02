"""Owners and Auditors replay an ended session's recording as one stream, never cached, and each replay is recorded.
A live session, a deleted or missing recording, and a key that no longer unwraps are refused without an event."""

from uuid import UUID, uuid4

from auth_helpers import add_grant, events, make_group, make_server, signed_in
from conftest import owner_session
from remote_helpers import a_source
from sqlalchemy import func, text, update

from app.desktop import guac
from app.remote import sessions
from app.remote.actions import REMOTE_SESSION_RECORDING_PLAYED
from app.remote.models import RemoteSession
from app.remote.recording import END, MAGIC, OUTPUT, RESIZE, Recorder, RecEvent, decode, resize_data
from app.remote.recording_crypto import wrap_key
from app.remote.sessions import SYSTEM


def _url(session_id: UUID) -> str:
    return f"/api/remote-sessions/{session_id}/recording"


async def _recorded(server, user, parts=(b"first", b"second", b"third"), *, close: bool = True) -> sessions.Opened:
    """A session of `user` whose recording holds `parts` of output, one piece each, closed unless `close` is False."""
    opened = await sessions.open_session(server, user, account="ops", reason=None, source=a_source())
    recorder = Recorder(opened.id, opened.key, max_bytes=1_000_000, cols=80, rows=24, now=lambda: 100.0)
    for part in parts:
        await recorder.output(part)
        await recorder.flush()
    if close:
        stored = await recorder.finish()
        await sessions.close_session(
            opened, end_reason="exited", exit_status=0, actor=SYSTEM, source=None, recording_bytes=stored
        )
    return opened


async def _set_row(session_id: UUID, **values) -> None:
    async with owner_session() as db:
        await db.execute(update(RemoteSession).where(RemoteSession.id == session_id).values(**values))
        await db.commit()


async def test_an_owner_and_an_auditor_replay_the_recording(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, as_owner):
        opened = await _recorded(server, owner)
        async with signed_in(api, clock, "auditor@example.com", "auditor") as (_, as_auditor):
            for client in (as_owner, as_auditor):
                answer = await client.get(_url(opened.id))
                assert answer.status_code == 200, answer.text
                assert answer.headers["content-type"] == "application/octet-stream"
                assert answer.headers["cache-control"] == "no-store"
                assert answer.content.startswith(MAGIC)
                assert decode(answer.content[len(MAGIC) :]) == [
                    RecEvent(0, RESIZE, resize_data(80, 24)),
                    RecEvent(0, OUTPUT, b"first"),
                    RecEvent(0, OUTPUT, b"second"),
                    RecEvent(0, OUTPUT, b"third"),
                    RecEvent(0, END, b""),
                ]


async def test_a_replay_is_recorded(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, _):
        opened = await _recorded(server, owner)
        async with signed_in(api, clock, "auditor@example.com", "auditor") as (auditor, as_auditor):
            assert (await as_auditor.get(_url(opened.id))).status_code == 200
    [event] = await events(REMOTE_SESSION_RECORDING_PLAYED)
    assert (event.actor_id, event.actor_name, event.result) == (str(auditor.id), "auditor", "success")
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id), "remote_session": str(opened.id)}
    assert event.result_detail == {"user_id": str(owner.id), "user_name": "owner", "protocol": "ssh"}
    assert (event.auth_method, event.mfa) == ("password", True)


async def test_a_live_a_deleted_and_an_unrecorded_session_are_refused_without_an_event(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        live = await _recorded(server, owner, close=False)
        deleted = await _recorded(server, owner)
        await _set_row(deleted.id, recording_deleted_at=func.now())
        unrecorded = await _recorded(server, owner)
        await _set_row(unrecorded.id, recording_key=None)
        for session_id, status, detail in (
            (live.id, 409, "still_live"),
            (deleted.id, 410, "recording_deleted"),
            (unrecorded.id, 410, "not_recorded"),
        ):
            answer = await client.get(_url(session_id))
            assert (answer.status_code, answer.json()) == (status, {"detail": detail})
    assert await events(REMOTE_SESSION_RECORDING_PLAYED) == []


async def test_a_key_that_does_not_unwrap_gives_409_undecryptable_without_an_event(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await _recorded(server, owner)
        await _set_row(opened.id, recording_key=wrap_key(opened.key, uuid4()))
        answer = await client.get(_url(opened.id))
        assert (answer.status_code, answer.json()) == (409, {"detail": "undecryptable"})
    assert await events(REMOTE_SESSION_RECORDING_PLAYED) == []


async def test_a_damaged_piece_ends_the_stream_without_end(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await _recorded(server, owner)
        async with owner_session() as db:
            await db.execute(
                text("UPDATE session_recording_chunks SET data = :d WHERE session_id = :id AND seq = 1"),
                {"d": b"x" * 40, "id": opened.id},
            )
            await db.commit()
        answer = await client.get(_url(opened.id))
        assert answer.status_code == 200, answer.text
        assert decode(answer.content[len(MAGIC) :]) == [
            RecEvent(0, RESIZE, resize_data(80, 24)),
            RecEvent(0, OUTPUT, b"first"),
        ]


async def test_an_admin_gets_403_and_an_unknown_id_404(api, clock):
    group = await make_group("staging")
    async with signed_in(api, clock, "admin@example.com") as (admin, as_admin):
        await add_grant(admin.id, group.id, "admin")
        answer = await as_admin.get(_url(uuid4()))
        assert (answer.status_code, answer.json()) == (403, {"detail": "forbidden"})
    denied = await events("access.denied")
    assert [(e.actor_id, e.result_detail) for e in denied] == [
        (str(admin.id), {"required": "owner_or_auditor", "route": "GET /api/remote-sessions/{session_id}/recording"}),
    ]
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, as_owner):
        answer = await as_owner.get(_url(uuid4()))
        assert (answer.status_code, answer.json()) == (404, {"detail": "not_found"})


async def test_a_desktop_replays_as_a_guacamole_dump_ending_with_the_marker(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "win-1", os="windows", port=3389)
    instructions = (b"4.size,1.0,4.1280,3.720;", b"4.sync,3.100;")
    pointer = b"5.mouse,2.10,2.20,1.0;"
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await sessions.open_session(
            server, owner, account="desk", reason=None, source=a_source(), protocol="rdp", port=3389
        )
        recorder = Recorder(opened.id, opened.key, max_bytes=1_000_000, cols=1280, rows=720, now=lambda: 100.0)
        await recorder.output(instructions[0])
        await recorder.flush()
        await recorder.input(pointer)
        await recorder.output(instructions[1])
        stored = await recorder.finish()
        await sessions.close_session(
            opened, end_reason="closed", exit_status=None, actor=SYSTEM, source=None, recording_bytes=stored
        )
        answer = await client.get(_url(opened.id))
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "application/octet-stream"
    assert answer.headers["x-recording-format"] == "guacamole"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.content == instructions[0] + pointer + instructions[1] + guac.MARKER
    [event] = await events(REMOTE_SESSION_RECORDING_PLAYED)
    assert event.result_detail == {"user_id": str(owner.id), "user_name": "owner", "protocol": "rdp"}


async def test_a_terminal_replay_has_no_format_header(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        opened = await _recorded(server, owner)
        answer = await client.get(_url(opened.id))
    assert answer.status_code == 200, answer.text
    assert "x-recording-format" not in answer.headers
    assert answer.content.startswith(MAGIC)
