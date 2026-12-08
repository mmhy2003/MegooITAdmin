import logging
import os
import uuid

import pytest
from auth_helpers import events, make_group, make_server, make_user
from conftest import owner_session
from remote_helpers import a_source, session_rows
from sqlalchemy import text
from vault_door_helpers import forget_master_key, open_column

from app.audit import Actor
from app.auth.service import actor_of
from app.core.config import Settings
from app.main import create_app
from app.remote import sessions
from app.remote.actions import (
    REMOTE_SESSION_CLOSED,
    REMOTE_SESSION_OPENED,
    REMOTE_SESSION_TERMINATED,
    REMOTE_SESSION_WATCHED,
)
from app.remote.models import RecordingChunk
from app.vault.crypto import is_sealed_blob
from app.vault.door import VaultUnavailable


@pytest.fixture
async def setting(clean_auth, vault_door):
    """A person, and a server of the production group, with the vault's master key registered."""
    user, _ = await make_user()
    group = await make_group("production")
    server = await make_server(group.id, "web-1", address="10.0.0.7", port=2222)
    return user, group, server


async def _open(user, server, *, account="ops", reason="Deploy 1.4"):
    return await sessions.open_session(server, user, account=account, reason=reason, source=a_source())


async def _started_ago(session_id, seconds: float) -> None:
    async with owner_session() as session:
        await session.execute(
            text("UPDATE remote_sessions SET started_at = now() - make_interval(secs => :s) WHERE id = :id"),
            {"s": seconds, "id": session_id},
        )
        await session.commit()


async def test_open_session_inserts_one_open_row(setting):
    user, group, server = setting
    opened = await _open(user, server)

    [row] = await session_rows()
    assert row.id == opened.id
    assert (row.user_id, row.server_id, row.server_name, row.server_group_id) == (user.id, server.id, "web-1", group.id)
    assert (row.account, row.reason, row.source_ip, row.protocol) == ("ops", "Deploy 1.4", "127.0.0.1", "ssh")
    assert row.ended_at is None and row.end_reason is None and row.exit_status is None
    assert (opened.server_id, opened.server_name, opened.group_id, opened.started_at) == (
        server.id,
        "web-1",
        group.id,
        row.started_at,
    )


async def test_open_session_records_the_opened_event(setting):
    user, group, server = setting
    opened = await _open(user, server)

    [event] = await events(REMOTE_SESSION_OPENED)
    assert event.result == "success"
    assert (event.actor_type, event.actor_id, event.actor_name) == ("human", str(user.id), user.name)
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id), "remote_session": str(opened.id)}
    assert event.reason == "Deploy 1.4"
    assert event.result_detail == {"account": "ops", "address": "10.0.0.7", "port": 2222, "protocol": "ssh"}
    assert (str(event.source_ip), event.auth_method, event.mfa) == ("127.0.0.1", "password", True)


async def test_open_count_counts_a_persons_open_sessions(setting):
    user, _, server = setting
    other, _ = await make_user(email="other@example.com", name="Otto", platform_role=None)
    opened = await _open(user, server)

    assert await sessions.open_count(user.id) == 1
    assert await sessions.open_count(other.id) == 0
    await sessions.close_session(opened, end_reason="exited", exit_status=0, actor=actor_of(user), source=a_source())
    assert await sessions.open_count(user.id) == 0


async def test_close_session_closes_the_row_and_returns_whole_seconds(setting):
    user, _, server = setting
    opened = await _open(user, server)
    await _started_ago(opened.id, 90.6)

    seconds = await sessions.close_session(
        opened, end_reason="exited", exit_status=3, actor=actor_of(user), source=a_source()
    )

    assert seconds == 90
    [row] = await session_rows()
    assert row.ended_at is not None
    assert (row.end_reason, row.exit_status) == ("exited", 3)


async def test_close_session_records_the_closed_event_once(setting):
    user, group, server = setting
    opened = await _open(user, server)
    await _started_ago(opened.id, 12.2)

    await sessions.close_session(opened, end_reason="idle", exit_status=None, actor=actor_of(user), source=a_source())
    again = await sessions.close_session(
        opened, end_reason="exited", exit_status=0, actor=actor_of(user), source=a_source()
    )

    [event] = await events(REMOTE_SESSION_CLOSED)
    assert event.result == "success"
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id), "remote_session": str(opened.id)}
    assert event.result_detail == {
        "reason": "idle",
        "duration_seconds": 12,
        "exit_status": None,
        "recording_bytes": None,
        "protocol": "ssh",
    }
    assert str(event.source_ip) == "127.0.0.1"
    assert again == 0
    [row] = await session_rows()
    assert (row.end_reason, row.exit_status) == ("idle", None)


async def test_open_session_stores_a_sealed_key(setting):
    user, _, server = setting
    opened = await _open(user, server)

    [row] = await session_rows()
    assert row.id == opened.id
    assert opened.key is not None
    assert is_sealed_blob(row.recording_key)
    assert open_column("recording-key", row.id, row.recording_key) == opened.key
    assert "key=" not in repr(opened)


async def test_open_session_without_a_master_key_raises_vault_unavailable_and_stores_nothing(setting):
    user, _, server = setting
    await forget_master_key()

    with pytest.raises(VaultUnavailable):
        await _open(user, server)
    assert await session_rows() == []
    assert await events(REMOTE_SESSION_OPENED) == []


async def test_close_session_stores_size_ender_and_note(setting):
    user, _, server = setting
    opened = await _open(user, server)
    owner = Actor.human("00000000-0000-0000-0000-000000000001", "Olive Owner")

    await sessions.close_session(
        opened,
        end_reason="terminated",
        exit_status=None,
        actor=owner,
        source=None,
        recording_bytes=123,
        ended_by_name="Olive Owner",
        end_note="stop",
    )

    [row] = await session_rows()
    assert (row.recording_bytes, row.ended_by_name, row.end_note) == (123, "Olive Owner", "stop")
    [event] = await events(REMOTE_SESSION_CLOSED)
    assert event.result_detail["reason"] == "terminated"
    assert event.result_detail["recording_bytes"] == 123
    assert (event.result_detail["ended_by"], event.result_detail["note"]) == ("Olive Owner", "stop")


async def test_a_plain_close_has_the_size_and_no_ender(setting):
    user, _, server = setting
    opened = await _open(user, server)

    await sessions.close_session(
        opened, end_reason="exited", exit_status=0, actor=actor_of(user), source=None, recording_bytes=40
    )

    [row] = await session_rows()
    assert (row.recording_bytes, row.ended_by_name, row.end_note) == (40, None, None)
    [event] = await events(REMOTE_SESSION_CLOSED)
    assert event.result_detail["recording_bytes"] == 40
    assert "ended_by" not in event.result_detail and "note" not in event.result_detail


async def test_close_stale_stores_the_chunks_size(setting):
    user, _, server = setting
    recorded, bare = await _open(user, server), await _open(user, server, account="deploy")
    async with owner_session() as session:
        session.add_all(
            [
                RecordingChunk(session_id=recorded.id, seq=0, data=b"x" * 10),
                RecordingChunk(session_id=recorded.id, seq=1, data=b"y" * 5),
            ]
        )
        await session.commit()

    await sessions.close_stale()

    sizes = {row.id: row.recording_bytes for row in await session_rows()}
    assert sizes == {recorded.id: 15, bare.id: 0}
    closed = {event.context["remote_session"]: event for event in await events(REMOTE_SESSION_CLOSED)}
    assert closed[str(recorded.id)].result_detail["recording_bytes"] == 15
    assert closed[str(bare.id)].result_detail["recording_bytes"] == 0


async def test_session_event_carries_the_session_and_its_person(setting):
    user, group, server = setting
    facts = sessions.SessionFacts(
        id=uuid.uuid4(), server_id=server.id, server_name="web-1", group_id=group.id, user_id=user.id, user_name="Ada"
    )
    owner = Actor.human(uuid.uuid4(), "Olive Owner")

    event = sessions.session_event(
        REMOTE_SESSION_WATCHED, facts, owner, source=a_source(), reason="Check", detail={"mode": "read_only"}
    )

    assert (event.action, event.result, event.actor) == (REMOTE_SESSION_WATCHED, "success", owner)
    assert (event.target.type, event.target.id, event.target.name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id), "remote_session": str(facts.id)}
    assert event.result_detail == {"user_id": str(user.id), "user_name": "Ada", "protocol": "ssh", "mode": "read_only"}
    assert (event.reason, event.source) == ("Check", a_source())


async def test_session_event_of_a_removed_server_has_no_target_id(setting):
    user, group, _ = setting
    facts = sessions.SessionFacts(
        id=uuid.uuid4(), server_id=None, server_name="web-1", group_id=group.id, user_id=user.id, user_name="Ada"
    )

    event = sessions.session_event(REMOTE_SESSION_WATCHED, facts, actor_of(user), source=None, result="failure")

    assert (event.target.id, event.target.name) == (None, "web-1")
    assert event.result == "failure" and event.reason is None
    assert event.result_detail == {"user_id": str(user.id), "user_name": "Ada", "protocol": "ssh"}


async def test_a_record_failure_leaves_no_row(setting, monkeypatch):
    user, _, server = setting

    async def broken(session, event):
        raise RuntimeError("the audit log is down")

    monkeypatch.setattr("app.remote.sessions.record", broken)
    with pytest.raises(RuntimeError):
        await _open(user, server)

    assert await session_rows() == []


async def test_attempt_event_is_a_failure_with_the_refusal(setting):
    user, group, server = setting
    event = sessions.attempt_event(
        server, user, account="ops", reason="Hotfix", source=a_source(), refusal="outside_allowed_hours"
    )

    assert (event.action, event.result) == (REMOTE_SESSION_OPENED, "failure")
    assert event.actor == actor_of(user)
    assert (event.target.type, event.target.id, event.target.name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id)}
    assert event.reason == "Hotfix"
    assert event.result_detail == {
        "reason": "outside_allowed_hours",
        "account": "ops",
        "address": "10.0.0.7",
        "port": 2222,
        "protocol": "ssh",
    }
    assert event.source == a_source()


async def test_a_desktop_is_opened_with_its_protocol_and_port(setting):
    user, group, server = setting
    opened = await sessions.open_session(
        server, user, account="Administrator", reason=None, source=a_source(), protocol="rdp", port=3389
    )

    [row] = await session_rows()
    assert row.protocol == "rdp"
    assert opened.protocol == "rdp"
    [event] = await events(REMOTE_SESSION_OPENED)
    assert event.result_detail == {"account": "Administrator", "address": "10.0.0.7", "port": 3389, "protocol": "rdp"}


async def test_a_desktop_attempt_carries_its_protocol_and_port(setting):
    user, _, server = setting
    event = sessions.attempt_event(
        server, user, account="ops", reason=None, source=None, refusal="unreachable", protocol="vnc", port=5900
    )

    assert event.result_detail == {
        "reason": "unreachable",
        "account": "ops",
        "address": "10.0.0.7",
        "port": 5900,
        "protocol": "vnc",
    }


async def test_a_desktops_closed_event_carries_its_protocol(setting):
    user, _, server = setting
    opened = await sessions.open_session(
        server, user, account="ops", reason=None, source=a_source(), protocol="rdp", port=3389
    )

    await sessions.close_session(opened, end_reason="closed", exit_status=None, actor=actor_of(user), source=None)

    [event] = await events(REMOTE_SESSION_CLOSED)
    assert event.result_detail["protocol"] == "rdp"


async def test_close_stale_keeps_the_protocol(setting):
    user, _, server = setting
    desktop = await sessions.open_session(server, user, account="ops", reason=None, source=None, protocol="vnc")
    terminal = await _open(user, server)

    await sessions.close_stale()

    closed = {event.context["remote_session"]: event for event in await events(REMOTE_SESSION_CLOSED)}
    assert closed[str(desktop.id)].result_detail["protocol"] == "vnc"
    assert closed[str(terminal.id)].result_detail["protocol"] == "ssh"


async def test_session_event_of_a_desktop_carries_its_protocol(setting):
    user, group, server = setting
    facts = sessions.SessionFacts(
        id=uuid.uuid4(),
        server_id=server.id,
        server_name="web-1",
        group_id=group.id,
        user_id=user.id,
        user_name="Ada",
        protocol="rdp",
    )

    event = sessions.session_event(REMOTE_SESSION_TERMINATED, facts, actor_of(user), source=None)

    assert event.result_detail == {"user_id": str(user.id), "user_name": "Ada", "protocol": "rdp"}


async def test_close_stale_closes_every_open_row_as_the_backend(setting):
    user, _, server = setting
    first, second = await _open(user, server), await _open(user, server, account="deploy")

    assert await sessions.close_stale() == 2
    assert await sessions.close_stale() == 0

    rows = await session_rows()
    assert {row.id for row in rows} == {first.id, second.id}
    assert all(row.end_reason == "backend_restarted" and row.ended_at is not None for row in rows)
    closed = await events(REMOTE_SESSION_CLOSED)
    assert {event.context["remote_session"] for event in closed} == {str(first.id), str(second.id)}
    for event in closed:
        assert (event.actor_type, event.actor_id, event.actor_name) == ("system", None, "backend")
        assert event.result_detail["reason"] == "backend_restarted"
        assert event.result_detail["exit_status"] is None
        assert event.source_ip is None


async def test_a_removed_servers_row_keeps_its_name_and_still_closes(setting):
    user, group, server = setting
    opened = await _open(user, server)
    async with owner_session() as session:
        await session.execute(text("DELETE FROM servers WHERE id = :id"), {"id": server.id})
        await session.commit()

    [row] = await session_rows()
    assert (row.server_id, row.server_name, row.server_group_id) == (None, "web-1", group.id)
    await sessions.close_session(opened, end_reason="not_found", exit_status=None, actor=actor_of(user), source=None)
    [row] = await session_rows()
    assert row.end_reason == "not_found"
    [event] = await events(REMOTE_SESSION_CLOSED)
    assert event.target_name == "web-1"


def _app():
    return create_app(Settings(database_url=os.environ["DATABASE_URL"], notification_sender=False))


async def test_the_lifespan_closes_stale_rows(setting):
    user, _, server = setting
    await _open(user, server)

    app = _app()
    async with app.router.lifespan_context(app):
        [row] = await session_rows()
        assert row.end_reason == "backend_restarted"


async def test_a_failed_sweep_does_not_stop_the_start(setting, monkeypatch, caplog):
    async def broken() -> int:
        raise RuntimeError("the database is down")

    monkeypatch.setattr("app.main.close_stale", broken)
    app = _app()
    with caplog.at_level(logging.ERROR, logger="app.main"):
        async with app.router.lifespan_context(app):
            pass

    assert "stale terminal sessions" in caplog.text
