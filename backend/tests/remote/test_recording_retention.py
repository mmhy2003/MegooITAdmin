import asyncio
import os

import pytest
from auth_helpers import events, make_group, make_server, make_user
from conftest import owner_session
from remote_helpers import a_source, session_rows, set_policy
from sqlalchemy import func, select, text

from app.audit import verify_chain
from app.auth.service import actor_of
from app.core.config import Settings
from app.core.db import SessionLocal
from app.main import create_app
from app.remote import retention, sessions
from app.remote.actions import REMOTE_SESSION_RECORDING_DELETED
from app.remote.models import RecordingChunk
from app.remote.policy import SessionPolicy
from app.remote.retention import Sweeper


@pytest.fixture
async def setting(clean_auth, clock, vault_door):
    """A person, and a server of a group that keeps recordings 30 days."""
    user, _ = await make_user()
    group = await make_group("production")
    await set_policy(group.id, SessionPolicy(recording_days=30))
    server = await make_server(group.id, "web-1", address="10.0.0.7", port=2222)
    return user, group, server


async def _recorded(user, server, *, chunks: int = 2):
    """A session with `chunks` pieces stored, still open."""
    opened = await sessions.open_session(server, user, account="ops", reason=None, source=a_source())
    async with owner_session() as session:
        session.add_all(RecordingChunk(session_id=opened.id, seq=seq, data=b"x" * 10) for seq in range(chunks))
        await session.commit()
    return opened


async def _ended(user, server, clock, days: float):
    """A recorded session that ended `days` before the clock's now."""
    opened = await _recorded(user, server)
    await sessions.close_session(
        opened, end_reason="exited", exit_status=0, actor=actor_of(user), source=a_source(), recording_bytes=20
    )
    async with owner_session() as session:
        await session.execute(
            text("UPDATE remote_sessions SET ended_at = CAST(:at AS timestamptz) - make_interval(secs => :s) WHERE id = :id"),
            {"at": clock.now, "s": days * 86400, "id": opened.id},
        )
        await session.commit()
    return opened


async def _chunk_count(session_id) -> int:
    async with owner_session() as session:
        return await session.scalar(
            select(func.count()).select_from(RecordingChunk).where(RecordingChunk.session_id == session_id)
        )


async def _row(session_id):
    return next(row for row in await session_rows() if row.id == session_id)


async def _chain_ok() -> bool:
    async with SessionLocal() as session:
        return (await verify_chain(session)).ok


async def test_a_recording_past_its_groups_days_is_deleted(setting, clock):
    user, group, server = setting
    opened = await _ended(user, server, clock, 31)

    assert await retention.sweep() == 1

    assert await _chunk_count(opened.id) == 0
    row = await _row(opened.id)
    assert row.recording_key is None
    assert row.recording_deleted_at == clock.now
    [event] = await events(REMOTE_SESSION_RECORDING_DELETED)
    assert (event.actor_type, event.actor_name) == ("system", "backend")
    assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "web-1")
    assert event.context == {"server_group_id": str(group.id), "remote_session": str(opened.id)}
    assert event.result_detail == {"recording_days": 30, "recording_bytes": 20}
    assert await _chain_ok()


async def test_a_recording_within_its_days_stays(setting, clock):
    user, _, server = setting
    opened = await _ended(user, server, clock, 29)

    assert await retention.sweep() == 0

    assert await _chunk_count(opened.id) == 2
    assert (await _row(opened.id)).recording_key is not None
    assert await events(REMOTE_SESSION_RECORDING_DELETED) == []


async def test_a_live_session_is_never_swept(setting, clock):
    user, _, server = setting
    opened = await _recorded(user, server)
    clock.advance(days=400)

    assert await retention.sweep() == 0

    assert await _chunk_count(opened.id) == 2
    assert (await _row(opened.id)).recording_key is not None


async def test_shortening_the_period_deletes_older_ones_at_the_next_sweep(setting, clock):
    user, group, server = setting
    await set_policy(group.id, SessionPolicy(recording_days=90))
    opened = await _ended(user, server, clock, 40)
    assert await retention.sweep() == 0

    await set_policy(group.id, SessionPolicy(recording_days=30))

    assert await retention.sweep() == 1
    assert await _chunk_count(opened.id) == 0
    [event] = await events(REMOTE_SESSION_RECORDING_DELETED)
    assert event.result_detail["recording_days"] == 30


async def test_a_deleted_groups_session_uses_90_days(setting, clock):
    user, group, server = setting
    kept = await _ended(user, server, clock, 89)
    swept = await _ended(user, server, clock, 91)
    async with owner_session() as session:
        await session.execute(text("DELETE FROM servers WHERE id = :id"), {"id": server.id})
        await session.execute(text("DELETE FROM server_groups WHERE id = :id"), {"id": group.id})
        await session.commit()

    assert await retention.sweep() == 1

    assert await _chunk_count(kept.id) == 2
    assert await _chunk_count(swept.id) == 0
    [event] = await events(REMOTE_SESSION_RECORDING_DELETED)
    assert event.context["remote_session"] == str(swept.id)
    assert event.result_detail["recording_days"] == 90
    assert await _chain_ok()


async def test_a_second_sweep_does_nothing(setting, clock):
    user, _, server = setting
    await _ended(user, server, clock, 31)
    assert await retention.sweep() == 1

    assert await retention.sweep() == 0

    assert len(await events(REMOTE_SESSION_RECORDING_DELETED)) == 1
    assert await _chain_ok()


class FakeRun:
    """Stands in for Sweeper.run: notes that it started, then waits until it is cancelled."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def __call__(self) -> None:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@pytest.mark.parametrize("on", [True, False])
async def test_the_lifespan_starts_the_sweeper_only_when_on(database_at_head, monkeypatch, on):
    fake = FakeRun()

    async def run(sweeper: Sweeper) -> None:
        await fake()

    monkeypatch.setattr(Sweeper, "run", run)
    app = create_app(
        Settings(database_url=os.environ["DATABASE_URL"], notification_sender=False, recording_sweeper=on)
    )
    async with app.router.lifespan_context(app):
        if on:
            await asyncio.wait_for(fake.started.wait(), timeout=5)
            assert not fake.cancelled
        else:
            await asyncio.sleep(0.05)
    assert fake.started.is_set() is on
    assert fake.cancelled is on
