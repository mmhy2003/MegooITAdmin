"""/api/agent-sessions: a person starts an agent session, writes to it, reads it and stops a turn; the Owner and an
Auditor read it too. Each write wakes the worker through the Valkey list."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from agents_helpers import make_profile, make_session, make_write_up
from approvals_helpers import as_role
from auth_helpers import add_grant, events, make_group, signed_in
from conftest import owner_session
from kb_helpers import draft, person_author, save_as
from sqlalchemy import select

from app.agents import live, queue
from app.agents.models import AgentMessage, AgentSession
from app.core.config import get_settings
from app.core.valkey import valkey_client
from app.kb import service as kb

SESSIONS = "/api/agent-sessions"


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


@asynccontextmanager
async def operator_of_a_group(api, clock, email: str):
    """signed_in for a person with an Operator grant on a new group of their own."""
    async with signed_in(api, clock, email) as (user, client):
        group = await make_group(f"group of {email}")
        await add_grant(user.id, group.id, role="operator")
        yield user, client


async def rows_of(session_id) -> list[AgentMessage]:
    async with owner_session() as session:
        query = select(AgentMessage).where(AgentMessage.session_id == UUID(str(session_id))).order_by(AgentMessage.seq)
        return list((await session.scalars(query)).all())


async def add_row(session_id, role: str, content, **usage) -> None:
    """Inserts a transcript row as the owner, as the worker would write it."""
    async with owner_session() as session:
        session.add(AgentMessage(session_id=UUID(str(session_id)), role=role, content=content, **usage))
        await session.commit()


async def end_session(session_id) -> None:
    async with owner_session() as session:
        found = await session.get(AgentSession, UUID(str(session_id)))
        found.ended_at = found.started_at
        await session.commit()


def start_body(profile_id, message: str = "Check the disk of web-1") -> dict:
    return {"agent_profile_id": str(profile_id), "message": message}


REPLY = {"text": "The disk is fine.", "tool_calls": []}
ASKED = {"text": None, "tool_calls": [{"id": "call_1", "name": "list_servers", "arguments": {}}]}
ANSWERED = {"call_id": "call_1", "tool": "list_servers", "is_error": False, "answer": [], "nonce": "0123456789abcdef"}
SAID_OF_AN_ENTRY = {
    "entry_id": "6f1c0000-0000-0000-0000-000000000002",
    "version": 3,
    "type": "resolution",
    "title": "Disk full",
    "state": "unreviewed",
    "servers": ["app-1"],
}
GIVEN_ENTRY = {
    **SAID_OF_AN_ENTRY,
    "group": "staging",
    "text": "Remove the old logs.",
    "note": "No person has checked this entry.",
}
GIVEN = {"event": "knowledge_given", "reason": None, "nonce": "fedcba9876543210", "entries": [GIVEN_ENTRY]}


# Who may start


async def test_the_owner_and_an_operator_of_a_group_may_start(api, clock, turns):
    beta = await make_profile("beta", model="openai/gpt-4o-mini")
    alpha = await make_profile("Alpha")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, owner):
        owner_profiles = await owner.get(f"{SESSIONS}/profiles")
        owner_start = await owner.post(SESSIONS, json=start_body(alpha))
    async with operator_of_a_group(api, clock, "op@example.com") as (_, operator):
        operator_profiles = await operator.get(f"{SESSIONS}/profiles")
        operator_start = await operator.post(SESSIONS, json=start_body(beta))

    expected = [
        {"id": str(alpha), "name": "Alpha", "model": "openai/megoo-stub"},
        {"id": str(beta), "name": "beta", "model": "openai/gpt-4o-mini"},
    ]
    assert (owner_profiles.status_code, owner_profiles.json()) == (200, expected)
    assert (operator_profiles.status_code, operator_profiles.json()) == (200, expected)
    assert owner_start.status_code == 200, owner_start.text
    assert operator_start.status_code == 200, operator_start.text


@pytest.mark.parametrize("platform_role", ["auditor", None])
async def test_a_person_without_a_grant_may_not_start(api, clock, platform_role):
    profile = await make_profile()
    async with signed_in(api, clock, "nobody@example.com", platform_role) as (_, client):
        profiles = await client.get(f"{SESSIONS}/profiles")
        started = await client.post(SESSIONS, json=start_body(profile))

    assert (profiles.status_code, profiles.json()) == (403, {"detail": "forbidden"})
    assert (started.status_code, started.json()) == (403, {"detail": "forbidden"})
    async with owner_session() as session:
        assert (await session.scalars(select(AgentSession))).all() == []


async def test_a_missing_profile_is_not_found(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(uuid4()))
    assert (started.status_code, started.json()) == (404, {"detail": "not_found"})


# Start


async def test_start_writes_the_session_the_message_and_the_event_and_wakes_the_worker(api, clock, turns):
    profile = await make_profile("probe", model="openai/megoo-stub")
    message = "  Check   the disk\nof " + "web-1 " * 30
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        started = await client.post(SESSIONS, json=start_body(profile, message))

    assert started.status_code == 200, started.text
    body = started.json()
    title = " ".join(message.split())[:80]
    assert len(title) == 80
    assert body["user_id"] == str(owner.id)
    assert (body["agent_profile_id"], body["profile_name"], body["backend"], body["model"]) == (
        str(profile),
        "probe",
        "litellm",
        "openai/megoo-stub",
    )
    assert (body["title"], body["ended_at"], body["turn_in_progress"]) == (title, None, True)
    assert (body["input_tokens"], body["output_tokens"], body["cost_microusd"]) == (0, 0, None)
    (row,) = body["messages"]
    assert (row["role"], row["content"], row["author_id"]) == ("user", {"text": message.strip()}, str(owner.id))

    (stored,) = await rows_of(body["id"])
    assert (stored.role, stored.author_id) == ("user", owner.id)
    (event,) = await events("agent_session.started")
    assert (event.actor_id, event.target_type, event.target_id, event.target_name) == (
        str(owner.id),
        "agent_session",
        body["id"],
        title,
    )
    assert event.result_detail == {"agent_profile_id": str(profile), "profile": "probe", "model": "openai/megoo-stub"}
    assert "disk" not in json.dumps(event.result_detail) and "disk" not in json.dumps(event.change)
    assert await turns() == [body["id"]]


async def test_start_answers_when_valkey_is_down(api, clock, monkeypatch, turns):
    profile = await make_profile()
    down = get_settings().model_copy(update={"valkey_url": "valkey://127.0.0.1:1/0"})
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        monkeypatch.setattr("app.core.valkey.get_settings", lambda: down)
        started = await client.post(SESSIONS, json=start_body(profile))

    assert started.status_code == 200, started.text
    assert len(await rows_of(started.json()["id"])) == 1


# Send


async def test_a_message_waits_for_the_turn_and_an_ended_session_takes_none(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        early = await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "And the memory?"})
        await add_row(session_id, "assistant", REPLY, input_tokens=11, output_tokens=7)
        sent = await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "  And the memory?  "})
        await add_row(session_id, "assistant", REPLY, input_tokens=11, output_tokens=7)
        await end_session(session_id)
        late = await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "Still there?"})

    assert (early.status_code, early.json()) == (409, {"detail": "turn_in_progress"})
    assert sent.status_code == 200, sent.text
    assert sent.json()["turn_in_progress"] is True
    assert (late.status_code, late.json()) == (409, {"detail": "session_ended"})
    rows = await rows_of(session_id)
    assert [(r.role, r.content.get("text"), r.author_id) for r in rows if r.role == "user"] == [
        ("user", "Check the disk of web-1", owner.id),
        ("user", "And the memory?", owner.id),
    ]
    (event,) = await events("agent_session.message_sent")
    assert (event.target_type, event.target_id) == ("agent_session", session_id)
    assert event.result_detail == {"seq": rows[2].seq}
    assert await turns() == [session_id, session_id]


async def test_only_its_person_writes_to_a_session(api, clock):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, owner):
        session_id = (await owner.post(SESSIONS, json=start_body(profile))).json()["id"]
    await add_row(session_id, "assistant", REPLY)
    async with operator_of_a_group(api, clock, "op@example.com") as (_, operator):
        sent = await operator.post(f"{SESSIONS}/{session_id}/messages", json={"message": "Hello"})
        unknown = await operator.post(f"{SESSIONS}/{uuid4()}/messages", json={"message": "Hello"})

    assert (sent.status_code, sent.json()) == (404, {"detail": "not_found"})
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "not_found"})


# Read


async def test_its_person_the_owner_and_an_auditor_read_a_session_and_no_one_else(api, clock):
    profile = await make_profile()
    async with operator_of_a_group(api, clock, "op@example.com") as (_, operator):
        session_id = (await operator.post(SESSIONS, json=start_body(profile))).json()["id"]
        mine = await operator.get(f"{SESSIONS}/{session_id}")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, owner):
        by_owner = await owner.get(f"{SESSIONS}/{session_id}")
    async with signed_in(api, clock, "auditor@example.com", "auditor") as (_, auditor):
        by_auditor = await auditor.get(f"{SESSIONS}/{session_id}")
    async with operator_of_a_group(api, clock, "other@example.com") as (_, other):
        by_other = await other.get(f"{SESSIONS}/{session_id}")
        unknown = await other.get(f"{SESSIONS}/{uuid4()}")

    assert mine.status_code == by_owner.status_code == by_auditor.status_code == 200
    assert mine.json() == by_owner.json() == by_auditor.json()
    assert (by_other.status_code, by_other.json()) == (404, {"detail": "not_found"})
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "not_found"})


async def test_a_read_filters_by_after_and_counts_every_row(api, clock):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        await add_row(session_id, "assistant", ASKED, input_tokens=100, output_tokens=20, cost_microusd=300)
        await add_row(session_id, "tool", ANSWERED)
        working = await client.get(f"{SESSIONS}/{session_id}")
        await add_row(session_id, "assistant", REPLY, input_tokens=150, output_tokens=30)
        replied = await client.get(f"{SESSIONS}/{session_id}")
        seqs = [row["seq"] for row in replied.json()["messages"]]
        after = await client.get(f"{SESSIONS}/{session_id}", params={"after": seqs[1]})

    assert working.json()["turn_in_progress"] is True
    assert [row["role"] for row in replied.json()["messages"]] == ["user", "assistant", "tool", "assistant"]
    assert replied.json()["turn_in_progress"] is False
    assert [row["seq"] for row in after.json()["messages"]] == seqs[2:]
    assert (after.json()["input_tokens"], after.json()["output_tokens"], after.json()["cost_microusd"]) == (
        250,
        50,
        300,
    )
    tool_row = after.json()["messages"][0]
    assert tool_row["content"] == {k: v for k, v in ANSWERED.items() if k != "nonce"}
    assert (tool_row["input_tokens"], tool_row["author_id"]) == (None, None)
    for answer in (working, replied, after):
        assert "nonce" not in answer.text and ANSWERED["nonce"] not in answer.text


async def test_given_entries_come_without_their_text(api, clock):
    profile = await make_profile()
    async with operator_of_a_group(api, clock, "op@example.com") as (_, operator):
        session_id = (await operator.post(SESSIONS, json=start_body(profile))).json()["id"]
        await add_row(session_id, "system", GIVEN)
        answers = [await operator.get(f"{SESSIONS}/{session_id}")]
    for role in ("owner", "auditor"):
        async with signed_in(api, clock, f"{role}@example.com", role) as (_, reader):
            answers.append(await reader.get(f"{SESSIONS}/{session_id}"))

    for answer in answers:
        assert answer.status_code == 200
        [_, given] = answer.json()["messages"]
        assert given["role"] == "system"
        assert given["content"] == {"event": "knowledge_given", "reason": None, "entries": [SAID_OF_AN_ENTRY]}
        for hidden in (GIVEN_ENTRY["text"], GIVEN_ENTRY["note"], GIVEN["nonce"]):
            assert hidden not in answer.text
        assert answer.json()["turn_in_progress"] is True  # what was given is no answer


# Write-ups

STARTED = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


def at(time: datetime) -> str:
    return time.isoformat().replace("+00:00", "Z")


async def resolution(author, group_id) -> UUID:
    """A resolution of the group, written by the person."""
    return (await save_as(await person_author(author), kb.create, group_id, "resolution", draft())).entry.id


async def test_a_session_shows_its_write_ups_and_counts_their_tokens(api, clock):
    profile = await make_profile()
    group = await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        started = (await client.post(SESSIONS, json=start_body(profile))).json()
        session_id = started["id"]
        await add_row(session_id, "assistant", REPLY, input_tokens=100, output_tokens=20)
        entry_id = await resolution(owner, group.id)
        later = STARTED + timedelta(minutes=20)
        done = await make_write_up(
            UUID(session_id), "done", 2, later, later + timedelta(minutes=1), entry_id, 1,
            input_tokens=30, output_tokens=4, cost_microusd=50,
        )
        failed = await make_write_up(
            UUID(session_id), "failed", 1, STARTED, reason="interrupted", input_tokens=5, output_tokens=1
        )
        read = await client.get(f"{SESSIONS}/{session_id}")
        sent = await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "And now?"})
        stopped = await client.post(f"{SESSIONS}/{session_id}/stop")
        await as_role("DELETE FROM kb_entries WHERE id = :id", {"id": entry_id})
        entry_gone = await client.get(f"{SESSIONS}/{session_id}")

    assert started["write_ups"] == []
    assert read.status_code == 200, read.text
    shown = [
        {
            "id": str(failed),
            "state": "failed",
            "reason": "interrupted",
            "attempt": 1,
            "started_at": at(STARTED),
            "finished_at": at(STARTED),
            "entry_id": None,
            "entry_title": None,
            "entry_version": None,
            "input_tokens": 5,
            "output_tokens": 1,
            "cost_microusd": None,
        },
        {
            "id": str(done),
            "state": "done",
            "reason": None,
            "attempt": 2,
            "started_at": at(later),
            "finished_at": at(later + timedelta(minutes=1)),
            "entry_id": str(entry_id),
            "entry_title": "Nginx will not start",
            "entry_version": 1,
            "input_tokens": 30,
            "output_tokens": 4,
            "cost_microusd": 50,
        },
    ]
    for answer in (read, sent, stopped):
        body = answer.json()
        assert body["write_ups"] == shown
        assert (body["input_tokens"], body["output_tokens"], body["cost_microusd"]) == (135, 25, 50)
    [_, without] = entry_gone.json()["write_ups"]
    assert (without["state"], without["entry_id"], without["entry_title"]) == ("done", None, None)


async def test_an_entry_the_reader_may_not_read_has_no_title(api, clock):
    group = await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, owner_client):
        entry_id = await resolution(owner, group.id)
        async with signed_in(api, clock, "op@example.com") as (operator, client):
            grant = await add_grant(operator.id, group.id, role="operator")
            session_id = await make_session(operator.id, None, ("assistant", REPLY))
            await make_write_up(session_id, "done", entry_id=entry_id, entry_version=1)
            before = await client.get(f"{SESSIONS}/{session_id}")
            await as_role("DELETE FROM role_grants WHERE id = :id", {"id": grant.id})
            read = await client.get(f"{SESSIONS}/{session_id}")
            ended = await client.post(f"{SESSIONS}/{session_id}/end")
        by_owner = await owner_client.get(f"{SESSIONS}/{session_id}")

    def entry_of(answer) -> tuple:
        [write_up] = answer.json()["write_ups"]
        return write_up["state"], write_up["entry_id"], write_up["entry_title"]

    assert entry_of(before) == entry_of(by_owner) == ("done", str(entry_id), "Nginx will not start")
    assert entry_of(read) == entry_of(ended) == ("done", None, None)
    for answer in (read, ended):
        assert str(entry_id) not in answer.text and "Nginx" not in answer.text


# Stop


async def test_a_stop_needs_a_turn_and_is_asked_once(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        stopped = await client.post(f"{SESSIONS}/{session_id}/stop")
        again = await client.post(f"{SESSIONS}/{session_id}/stop")
        await add_row(session_id, "system", {"event": "turn_stopped"})
        idle = await client.post(f"{SESSIONS}/{session_id}/stop")

    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["messages"][-1]["content"] == {"event": "stop_requested", "by": str(owner.id)}
    assert (again.status_code, again.json()) == (409, {"detail": "stop_requested"})
    assert (idle.status_code, idle.json()) == (409, {"detail": "no_turn"})
    notes = [r for r in await rows_of(session_id) if r.role == "system"]
    assert [n.content for n in notes] == [{"event": "stop_requested", "by": str(owner.id)}, {"event": "turn_stopped"}]
    (event,) = await events("agent_session.stop_requested")
    assert (event.actor_id, event.target_id) == (str(owner.id), session_id)
    assert await turns() == [session_id, session_id]


async def test_the_owner_stops_a_turn_of_another_person_and_an_admin_may_not(api, clock):
    profile = await make_profile()
    async with operator_of_a_group(api, clock, "op@example.com") as (_, operator):
        session_id = (await operator.post(SESSIONS, json=start_body(profile))).json()["id"]
    async with signed_in(api, clock, "admin@example.com") as (admin, admin_client):
        group = await make_group("admin's group")
        await add_grant(admin.id, group.id, role="admin")
        by_admin = await admin_client.post(f"{SESSIONS}/{session_id}/stop")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, owner_client):
        by_owner = await owner_client.post(f"{SESSIONS}/{session_id}/stop")

    assert (by_admin.status_code, by_admin.json()) == (404, {"detail": "not_found"})
    assert by_owner.status_code == 200, by_owner.text
    assert by_owner.json()["messages"][-1]["content"] == {"event": "stop_requested", "by": str(owner.id)}


# End

ENDED = {"event": "session_ended", "reason": "ended_by_person"}


async def test_its_person_ends_a_session_once_and_it_takes_no_message_after(api, clock, turns):
    profile = await make_profile()
    async with operator_of_a_group(api, clock, "op@example.com") as (operator, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        await add_row(session_id, "assistant", REPLY, input_tokens=11, output_tokens=7, cost_microusd=40)
        pushed = await turns()
        ended = await client.post(f"{SESSIONS}/{session_id}/end")
        again = await client.post(f"{SESSIONS}/{session_id}/end")
        late = await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "Still there?"})

    assert ended.status_code == 200, ended.text
    body = ended.json()
    assert body["ended_at"] is not None
    assert body["messages"][-1]["role"] == "system"
    assert body["messages"][-1]["content"] == ENDED
    assert (again.status_code, again.json()) == (409, {"detail": "session_ended"})
    assert (late.status_code, late.json()) == (409, {"detail": "session_ended"})
    rows = await rows_of(session_id)
    assert [r.content for r in rows if r.role == "system"] == [ENDED]
    (event,) = await events("agent_session.ended")
    assert (event.actor_id, event.target_type, event.target_id) == (str(operator.id), "agent_session", session_id)
    assert event.result_detail == {
        "reason": "ended_by_person",
        "input_tokens": 11,
        "output_tokens": 7,
        "cost_microusd": 40,
    }
    assert await turns() == pushed


async def test_ending_a_session_records_the_write_ups_tokens(api, clock):
    async with signed_in(api, clock, "op@example.com") as (operator, client):
        session_id = await make_session(operator.id, None)
        await add_row(session_id, "assistant", REPLY, input_tokens=11, output_tokens=7, cost_microusd=40)
        await make_write_up(session_id, "nothing_written", input_tokens=5, output_tokens=2, cost_microusd=3)
        ended = await client.post(f"{SESSIONS}/{session_id}/end")

    assert ended.status_code == 200, ended.text
    body = ended.json()
    assert [write_up["state"] for write_up in body["write_ups"]] == ["nothing_written"]
    used = {"input_tokens": 16, "output_tokens": 9, "cost_microusd": 43}
    assert {name: body[name] for name in used} == used
    (event,) = await events("agent_session.ended")
    assert event.result_detail == {"reason": "ended_by_person", **used}


async def test_an_owed_turn_keeps_a_session_from_ending(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        ended = await client.post(f"{SESSIONS}/{session_id}/end")
        read = await client.get(f"{SESSIONS}/{session_id}")

    assert (ended.status_code, ended.json()) == (409, {"detail": "turn_in_progress"})
    assert read.json()["ended_at"] is None
    assert [r.role for r in await rows_of(session_id)] == ["user"]
    assert await events("agent_session.ended") == []
    assert await turns() == [session_id]


async def test_only_its_person_ends_a_session(api, clock):
    profile = await make_profile()
    async with operator_of_a_group(api, clock, "op@example.com") as (_, operator):
        session_id = (await operator.post(SESSIONS, json=start_body(profile))).json()["id"]
    await add_row(session_id, "assistant", REPLY)
    answers = []
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, owner):
        answers.append(await owner.post(f"{SESSIONS}/{session_id}/end"))
    async with signed_in(api, clock, "auditor@example.com", "auditor") as (_, auditor):
        answers.append(await auditor.post(f"{SESSIONS}/{session_id}/end"))
    async with operator_of_a_group(api, clock, "other@example.com") as (_, other):
        answers.append(await other.post(f"{SESSIONS}/{session_id}/end"))
        answers.append(await other.post(f"{SESSIONS}/{uuid4()}/end"))

    assert [(a.status_code, a.json()) for a in answers] == [(404, {"detail": "not_found"})] * 4
    assert [r.role for r in await rows_of(session_id)] == ["user", "assistant"]
    assert await events("agent_session.ended") == []


# The secret scan

SECRET_LIKE = "the password=hunter2hunter2 for web-1"
REFUSED = {"detail": {"reason": "secret_like", "findings": [{"kind": "assignment", "start": 13, "end": 27}]}}
OVERRIDDEN = {"overridden": True, "kinds": ["assignment"], "count": 1}


async def test_a_secret_like_message_starts_no_session(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, SECRET_LIKE))

    assert (started.status_code, started.json()) == (422, REFUSED)
    assert "hunter2hunter2" not in started.text
    async with owner_session() as session:
        assert (await session.scalars(select(AgentSession))).all() == []
        assert (await session.scalars(select(AgentMessage))).all() == []
    assert await events("agent_session.started") == []
    assert await turns() == []


async def test_a_secret_like_message_is_not_sent(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        await add_row(session_id, "assistant", REPLY)
        sent = await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": SECRET_LIKE})

    assert (sent.status_code, sent.json()) == (422, REFUSED)
    assert "hunter2hunter2" not in sent.text
    assert [r.role for r in await rows_of(session_id)] == ["user", "assistant"]
    assert await events("agent_session.message_sent") == []
    assert await turns() == [session_id]


async def test_a_secret_like_message_the_person_overrides_is_stored_as_typed(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, SECRET_LIKE) | {"allow_secret_like": True})
        session_id = started.json()["id"]
        await add_row(session_id, "assistant", REPLY)
        body = {"message": SECRET_LIKE, "allow_secret_like": True}
        sent = await client.post(f"{SESSIONS}/{session_id}/messages", json=body)

    assert started.status_code == 200, started.text
    assert sent.status_code == 200, sent.text
    rows = await rows_of(session_id)
    assert [r.content["text"] for r in rows if r.role == "user"] == [SECRET_LIKE, SECRET_LIKE]
    (start_event,) = await events("agent_session.started")
    (sent_event,) = await events("agent_session.message_sent")
    assert start_event.result_detail["secret_like"] == OVERRIDDEN
    assert sent_event.result_detail == {"seq": rows[2].seq, "secret_like": OVERRIDDEN}
    for event in (start_event, sent_event):
        assert "hunter2hunter2" not in json.dumps([event.result_detail, event.change])
    assert await turns() == [session_id, session_id]


async def test_findings_count_from_the_text_as_sent_with_its_leading_whitespace(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, "\n  " + SECRET_LIKE))

    assert started.status_code == 422, started.text
    ((place,),) = [started.json()["detail"]["findings"]]
    assert (place["start"], place["end"]) == (16, 30)
    assert ("\n  " + SECRET_LIKE)[place["start"] : place["end"]] == "hunter2hunter2"


async def test_an_overridden_message_leaves_no_secret_like_text_in_the_title(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, SECRET_LIKE) | {"allow_secret_like": True})

    assert started.status_code == 200, started.text
    assert started.json()["title"] == "the password=[SECRET-LIKE] for web-1"
    (event,) = await events("agent_session.started")
    assert event.target_name == "the password=[SECRET-LIKE] for web-1"


async def test_a_blank_message_is_refused(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, " \n\t "))

    assert started.status_code == 422, started.text
    assert await turns() == []


async def test_a_message_without_secret_like_text_records_no_secret_like(api, clock, turns):
    profile = await make_profile()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile) | {"allow_secret_like": True})
        session_id = started.json()["id"]
        await add_row(session_id, "assistant", REPLY)
        await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "And the memory?"})

    (start_event,) = await events("agent_session.started")
    (sent_event,) = await events("agent_session.message_sent")
    assert "secret_like" not in start_event.result_detail
    assert "secret_like" not in sent_event.result_detail


async def test_a_message_too_long_is_refused_without_its_text_as_it_may_hold_a_secret(api, clock, turns):
    profile = await make_profile()
    message = "hunter2hunter2 " * 1093  # 16,395 characters
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        started = await client.post(SESSIONS, json=start_body(profile, message))

    assert started.status_code == 422, started.text
    assert "hunter2hunter2" not in started.text
    assert await turns() == []


# The live channel


@pytest.fixture
async def notes():
    """Listens on every session's live channel; `published()` answers the (channel, message) pairs sent so far."""
    client = valkey_client()
    pubsub = client.pubsub()
    await pubsub.psubscribe(f"{live.PREFIX}*")
    await pubsub.get_message(timeout=1.0)  # the subscribe confirmation

    async def published() -> list[tuple[str, dict]]:
        found = []
        while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.3)) is not None:
            found.append((message["channel"].decode(), json.loads(message["data"])))
        return found

    yield published
    await pubsub.aclose()
    await client.aclose()


async def test_start_send_stop_and_end_each_say_changed_on_the_sessions_channel(api, clock, notes):
    profile = await make_profile()
    changed = {"v": 1, "type": "changed"}
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        session_id = (await client.post(SESSIONS, json=start_body(profile))).json()["id"]
        channel = live.channel(UUID(session_id))
        assert await notes() == [(channel, changed)]
        assert (await client.post(f"{SESSIONS}/{session_id}/stop")).status_code == 200
        assert await notes() == [(channel, changed)]
        await add_row(session_id, "system", {"event": "turn_stopped"})
        assert (await client.post(f"{SESSIONS}/{session_id}/messages", json={"message": "And?"})).status_code == 200
        assert await notes() == [(channel, changed)]
        await add_row(session_id, "assistant", REPLY)
        assert (await client.post(f"{SESSIONS}/{session_id}/end")).status_code == 200
        assert await notes() == [(channel, changed)]
        assert (await client.post(f"{SESSIONS}/{session_id}/end")).status_code == 409
        assert await notes() == []
