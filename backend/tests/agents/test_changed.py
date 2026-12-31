"""Which session owes a write-up: one in which an approved change ran since the last write-up that ended for good began.
A write-up that was stopped, or that failed once, leaves it owed."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from agents_helpers import ASK, make_session, make_write_up
from approvals_helpers import as_role, make_tool_call
from conftest import owner_session
from gateway_helpers import make_person
from sqlalchemy import select

from app.agents.changed import last_change, write_up_owed
from app.agents.models import AgentSession

NOW = datetime(2026, 7, 1, 12, tzinfo=UTC)
BEFORE, AFTER = NOW - timedelta(minutes=5), NOW + timedelta(minutes=5)


@pytest.fixture
async def session_id(clean_auth) -> UUID:
    return await make_session(await make_person("ada@example.com"), None, ASK)


async def ran(session_id: UUID, risk_class: str = "change", state: str = "run", at: datetime = NOW) -> None:
    """A tool call of the session that ended at `at`."""
    person = await as_role("SELECT user_id FROM agent_sessions WHERE id = :id", {"id": session_id})
    await as_role(
        "UPDATE tool_calls SET risk_class = :risk_class, state = :state, finished_at = :at WHERE id = :id",
        {
            "id": await make_tool_call(person, session_id=session_id),
            "risk_class": risk_class,  # with the state: a forbidden call is only ever blocked
            "state": state,
            "at": at,
        },
    )


async def owes(session_id: UUID) -> bool:
    async with owner_session() as db:
        found = await db.scalar(
            select(AgentSession.id).where(AgentSession.id == session_id, write_up_owed(AgentSession.id))
        )
        return found is not None


async def test_a_session_without_a_tool_call_owes_nothing(session_id):
    assert not await owes(session_id)


@pytest.mark.parametrize(
    ("risk_class", "state"),
    [
        ("platform_read", "run"),
        ("server_read", "run"),
        ("change", "rejected"),
        ("change", "blocked"),
        ("change", "failed"),
        ("forbidden", "blocked"),
    ],
)
async def test_what_changed_nothing_owes_nothing(session_id, risk_class, state):
    await ran(session_id, risk_class, state)

    assert not await owes(session_id)


async def test_a_change_that_waits_for_a_person_owes_nothing(session_id):
    person = await as_role("SELECT user_id FROM agent_sessions WHERE id = :id", {"id": session_id})
    await make_tool_call(person, "change", session_id)

    assert not await owes(session_id)


@pytest.mark.parametrize("risk_class", ["change", "destructive"])
async def test_a_change_owes_a_write_up(session_id, risk_class):
    await ran(session_id, risk_class)

    assert await owes(session_id)


async def test_a_change_of_another_session_owes_nothing_here(session_id):
    other = await make_session(await make_person("bob@example.com"), None, ASK)
    await ran(other)

    assert not await owes(session_id)
    assert await owes(other)


@pytest.mark.parametrize(
    ("state", "attempt", "owed"),
    [
        ("done", 1, False),
        ("nothing_written", 1, False),
        ("skipped", 1, False),
        ("failed", 2, False),
        ("failed", 1, True),
        ("stopped", 1, True),
        ("stopped", 2, True),
        ("running", 1, True),
    ],
)
async def test_a_write_up_that_ended_for_good_covers_the_change(session_id, state, attempt, owed):
    await ran(session_id)
    await make_write_up(session_id, state, attempt, started_at=AFTER)

    assert await owes(session_id) is owed


@pytest.mark.parametrize(("state", "attempt"), [("done", 1), ("nothing_written", 1), ("skipped", 1), ("failed", 2)])
async def test_a_later_change_owes_one_again(session_id, state, attempt):
    await ran(session_id, at=BEFORE)
    await make_write_up(session_id, state, attempt, started_at=NOW)
    assert not await owes(session_id)

    await ran(session_id, at=AFTER)

    assert await owes(session_id)


@pytest.mark.parametrize(("state", "attempt"), [("done", 1), ("nothing_written", 1), ("skipped", 1), ("failed", 2)])
async def test_a_later_change_of_another_session_owes_nothing_here(session_id, state, attempt):
    # Each session is measured by its own last change, not by the newest of all.
    other = await make_session(await make_person("bob@example.com"), None, ASK)
    await ran(session_id, at=BEFORE)
    await make_write_up(session_id, state, attempt, started_at=NOW)

    await ran(other, at=AFTER)

    assert not await owes(session_id)
    assert await owes(other)


async def test_the_last_change_is_the_newest_approved_one(session_id):
    await ran(session_id, at=BEFORE)
    await ran(session_id, "destructive", at=NOW)
    await ran(session_id, "server_read", at=AFTER)

    async with owner_session() as db:
        assert await db.scalar(select(last_change(AgentSession.id)).where(AgentSession.id == session_id)) == NOW
