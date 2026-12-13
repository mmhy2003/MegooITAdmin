"""GET /api/agent-sessions: a person lists their own agent sessions, the newest message first, each with its state."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from approvals_helpers import as_role, make_approval
from auth_helpers import signed_in
from conftest import owner_session

from app.agents import queue
from app.agents.models import AgentMessage, AgentSession
from app.core.valkey import valkey_client

SESSIONS = "/api/agent-sessions"
T0 = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)

REPLY = {"text": "The disk is fine.", "tool_calls": []}
ASKED = {"text": None, "tool_calls": [{"id": "call_1", "name": "run_command", "arguments": {}}]}


@pytest.fixture(autouse=True)
async def turns():
    """The Valkey list of owed turns, emptied before and after each test; `ids()` reads it, oldest push first."""
    client = valkey_client()
    await client.delete(queue.QUEUE)

    async def ids() -> list[str]:
        return [item.decode() for item in reversed(await client.lrange(queue.QUEUE, 0, -1))]

    yield ids
    await client.delete(queue.QUEUE)
    await client.aclose()


async def make_session(user_id, started_at: datetime, *, title: str = "probe", ended: bool = False) -> UUID:
    """Inserts a session of the person as the owner, as start would write it."""
    async with owner_session() as session:
        found = AgentSession(
            id=uuid4(),
            user_id=user_id,
            profile_name="probe",
            backend="litellm",
            model="openai/megoo-stub",
            title=title,
            started_at=started_at,
            ended_at=started_at if ended else None,
        )
        session.add(found)
        await session.commit()
        return found.id


async def add_row(session_id, role: str, content, at: datetime) -> None:
    """Inserts a transcript row as the owner at the given time, as the worker would write it."""
    async with owner_session() as session:
        session.add(AgentMessage(session_id=session_id, role=role, content=content, created_at=at))
        await session.commit()


async def make_tool_call(session_id: UUID) -> UUID:
    return await as_role(
        "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
        " VALUES (gen_random_uuid(), :session, 'run_command', '{}', 'change', 'pending') RETURNING id",
        {"session": session_id},
    )


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


async def test_a_person_lists_only_their_own_sessions_the_owner_too(api, clock):
    async with signed_in(api, clock, "op@example.com") as (operator, operator_client):
        async with signed_in(api, clock, "owner@example.com", "owner") as (owner, owner_client):
            mine = await make_session(operator.id, at(0), title="mine")
            owners = await make_session(owner.id, at(1), title="the owner's")
            operator_list = await operator_client.get(SESSIONS)
            owner_list = await owner_client.get(SESSIONS)

    assert operator_list.status_code == 200, operator_list.text
    assert [item["id"] for item in operator_list.json()["items"]] == [str(mine)]
    assert [item["id"] for item in owner_list.json()["items"]] == [str(owners)]


async def test_the_newest_message_comes_first_and_gives_last_message_at(api, clock):
    async with signed_in(api, clock, "op@example.com") as (user, client):
        quiet = await make_session(user.id, at(5), title="quiet")
        older = await make_session(user.id, at(0), title="older")
        await add_row(older, "user", {"text": "hello"}, at(10))
        await add_row(older, "assistant", REPLY, at(11))
        listed = await client.get(SESSIONS)

    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert [(item["id"], item["last_message_at"]) for item in body["items"]] == [
        (str(older), "2026-05-01T09:11:00Z"),
        (str(quiet), "2026-05-01T09:05:00Z"),
    ]
    assert body["items"][0] == {
        "id": str(older),
        "title": "older",
        "profile_name": "probe",
        "model": "openai/megoo-stub",
        "started_at": "2026-05-01T09:00:00Z",
        "ended_at": None,
        "last_message_at": "2026-05-01T09:11:00Z",
        "state": "idle",
    }
    assert body["next_before"] is None


async def test_each_session_says_its_state(api, clock):
    async with signed_in(api, clock, "op@example.com") as (user, client):
        working = await make_session(user.id, at(0))
        await add_row(working, "user", {"text": "check the disk"}, at(1))

        waiting = await make_session(user.id, at(2))
        await add_row(waiting, "user", {"text": "restart nginx"}, at(3))
        await add_row(waiting, "assistant", ASKED, at(4))
        await make_approval(await make_tool_call(waiting), None, "systemctl restart nginx")

        pending_call_only = await make_session(user.id, at(5))
        await add_row(pending_call_only, "user", {"text": "restart nginx"}, at(6))
        await make_tool_call(pending_call_only)

        idle = await make_session(user.id, at(7))
        await add_row(idle, "user", {"text": "hello"}, at(8))
        await add_row(idle, "assistant", REPLY, at(9))

        ended = await make_session(user.id, at(10), ended=True)
        await add_row(ended, "user", {"text": "hello"}, at(11))

        listed = await client.get(SESSIONS)

    assert listed.status_code == 200, listed.text
    states = {item["id"]: item["state"] for item in listed.json()["items"]}
    assert states == {
        str(working): "working",
        str(waiting): "waiting_approval",
        str(pending_call_only): "working",
        str(idle): "idle",
        str(ended): "ended",
    }


async def test_a_full_page_gives_next_before_and_before_gives_the_next_page(api, clock):
    async with signed_in(api, clock, "op@example.com") as (user, client):
        ids = [await make_session(user.id, at(minute)) for minute in range(3)]
        first = await client.get(SESSIONS, params={"limit": 2})
        second = await client.get(SESSIONS, params={"limit": 2, "before": first.json()["next_before"]})

    assert first.status_code == 200, first.text
    assert [item["id"] for item in first.json()["items"]] == [str(ids[2]), str(ids[1])]
    assert first.json()["next_before"] == iso(at(1))
    assert second.status_code == 200, second.text
    assert [item["id"] for item in second.json()["items"]] == [str(ids[0])]
    assert second.json()["next_before"] is None


@pytest.mark.parametrize("limit", [0, 101])
async def test_a_limit_out_of_range_is_refused(api, clock, limit):
    async with signed_in(api, clock, "op@example.com") as (_, client):
        listed = await client.get(SESSIONS, params={"limit": limit})
    assert listed.status_code == 422
