"""One write-up, as the worker's role, against the real gateway and a scripted model: the platform asks the agent of a
session that changed something for a resolution, and keeps how that ended in a row of its own, with its audit event.
The transcript stays as it is. A session that is not due, or whose turn lock is held, is left alone; without a model to
ask the write-up is skipped. The loop's passes find the due sessions, run two at most, stop one for a person's message
and try again one that failed or that a restart cut."""

import asyncio
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from acp_helpers import acp_world, make_acp_profile
from agents_helpers import (
    ASK,
    add_row,
    ended_at,
    make_profile,
    make_session,
    make_write_up,
    proposing,
    roles_of,
    tool_calls,
)
from approvals_helpers import as_role, end_tool_call, insert_execution, make_allowlist_entry, make_tool_call
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import TEST_KEY, make_person
from kb_tools_helpers import kb_world  # noqa: F401  (a fixture)
from model_stub import ModelStub, Seen, chat_seen
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from vault_door_helpers import AGENT_TOKEN, GATEWAY_TOKEN, caller_door, refusing_door, vault_app

from app.agents import actions
from app.agents.driver import AgentSaid, SandboxEnded, SandboxStarted, ToolCallAsked, TurnEnded
from app.agents.models import AgentWriteUp
from app.agents.worker import store, write_ups
from app.agents.worker.lock import LOCK_CLASS
from app.agents.worker.runner import Runner
from app.agents.worker.write_ups import WriteUps
from app.agents.write_up_request import REQUEST
from app.core.config import get_settings
from app.kb.models import KbEntry, KbEntryCommand, KbVersion, KbWorked
from app.vault.door import use_door

REPLY = ("assistant", {"text": "Nginx runs again.", "tool_calls": []})
BODY = "## Symptom\nNginx is down.\n## Cause\nPort 80 was taken.\n## Fix\nStop apache2.\n## How it was checked\ncurl"
NEW = {"type": "resolution", "title": "Nginx down", "body": BODY, "servers": ["web-1"]}
ENTRY_ID = re.compile(r'\\*"id\\*":\s*\\*"([0-9a-f-]{36})')  # also through JSON inside JSON strings
DONE_TEXT = "I wrote it down."


@dataclass
class World:
    stub: ModelStub
    inventory: Any
    sessions: Any
    settings: Any
    vault: Any
    url: str

    def write_ups(self, **over: Any) -> WriteUps:
        return WriteUps(self.sessions, self.settings, **{"vault": lambda: self.vault, **over})


@pytest.fixture
async def world(kb_world, worker_sessions, executor_sessions):  # noqa: F811
    settings = get_settings().model_copy(update={"gateway_url": kb_world.url, "gateway_session_key": TEST_KEY})
    vault = caller_door(vault_app(executor_sessions), AGENT_TOKEN)
    async with ModelStub() as stub:
        yield World(stub, kb_world.inventory, worker_sessions, settings, vault, kb_world.url)


async def change(inventory, session_id: UUID) -> UUID:
    """The execution of an approved change that ran now on web-1 in the agent session."""
    server, command = inventory.staging, f"systemctl restart {uuid4()}"
    tool_call_id = await make_tool_call(inventory.owner, "change", session_id)
    execution_id = await insert_execution(
        server_id=server.id,
        command=command,
        allowlist_id=await make_allowlist_entry(server.id, command, inventory.owner),
        tool_call_id=tool_call_id,
    )
    await as_role(
        "UPDATE executions SET finished_at = clock_timestamp(), exit_status = 0 WHERE id = :id", {"id": execution_id}
    )
    await end_tool_call(tool_call_id, "run", "completed")
    return execution_id


async def age(session_id: UUID, minutes: int = 11) -> None:
    """The session's messages were written `minutes` ago."""
    await as_role(
        "UPDATE agent_messages SET created_at = now() - make_interval(mins => :minutes) WHERE session_id = :id",
        {"id": session_id, "minutes": minutes},
    )


async def due(world, person: UUID | None = None, **profile) -> UUID:
    """A quiet session of the person, the Admin unless told, that changed something, on a new profile at the stub."""
    profile_id = await make_profile(api_base=world.stub.url, **{"key": "sk-provider", **profile})
    session_id = await make_session(person or world.inventory.admin, profile_id, ASK, REPLY)
    await change(world.inventory, session_id)
    await age(session_id)
    return session_id


async def rows_of(session_id: UUID) -> list[AgentWriteUp]:
    async with owner_session() as db:
        query = select(AgentWriteUp).where(AgentWriteUp.session_id == session_id).order_by(AgentWriteUp.started_at)
        return list(await db.scalars(query))


async def everything(model) -> list:
    async with owner_session() as db:
        return list(await db.scalars(select(model)))


def writes_up(seen):
    """The model's policy: search, write the resolution, report that it worked, then say so."""
    if not isinstance(seen, Seen):
        seen = chat_seen({"messages": seen})

    def calling(name: str, arguments: dict) -> dict:
        offered = next((tool for tool in seen.tools if tool.endswith(name)), name)
        return {"tool_calls": [{"name": offered, "arguments": arguments}]}

    if not seen.results:
        return calling("kb_search", {"query": "nginx down"})
    tool, answer = seen.results[-1]
    if tool.endswith("kb_search"):
        return calling("kb_write", NEW)
    if tool.endswith("kb_write"):
        entry_id = ENTRY_ID.search(answer).group(1)
        return calling("resolution_worked", {"entry_id": entry_id, "evidence": "The page answers 200 again."})
    return {"text": DONE_TEXT}


async def assert_written_and_worked(session_id: UUID, before: list, calls: int) -> None:
    [row] = await rows_of(session_id)
    [entry] = await everything(KbEntry)
    [version] = await everything(KbVersion)
    assert (row.state, row.reason, row.attempt) == ("done", None, 1)
    assert (row.entry_id, row.entry_version) == (entry.id, 1)
    assert row.finished_at > row.started_at
    assert (row.input_tokens, row.output_tokens) == (11 * calls, 7 * calls)
    assert (version.body, version.author_type, version.agent_session_id) == (BODY, "agent", session_id)
    assert len(await everything(KbEntryCommand)) == 1
    [worked] = await everything(KbWorked)
    assert (worked.entry_id, worked.session_id) == (entry.id, session_id)
    assert await roles_of(session_id) == before
    [ended] = await events(actions.AGENT_SESSION_WRITE_UP_ENDED)
    assert (ended.actor_type, ended.actor_id, ended.result) == ("agent", str(session_id), "success")
    assert (ended.target_type, ended.target_id) == ("agent_session", str(session_id))
    assert ended.context == {"agent_session_id": str(session_id)}
    assert ended.result_detail == {
        "state": "done",
        "reason": None,
        "attempt": 1,
        "entry_id": str(entry.id),
        "entry_version": 1,
        "input_tokens": 11 * calls,
        "output_tokens": 7 * calls,
    }


async def test_a_write_up_writes_a_resolution_and_reports_it_worked(world):
    world.stub.policy = writes_up
    session_id = await due(world)
    before = await roles_of(session_id)

    await world.write_ups().write_up(session_id)

    await assert_written_and_worked(session_id, before, calls=4)
    [first, *_] = world.stub.requests
    assert first["authorization"] == "Bearer sk-provider"
    assert first["body"]["messages"][-1] == {"role": "user", "content": REQUEST}
    offered = {tool["function"]["name"] for tool in first["body"]["tools"]}
    assert offered == {"kb_search", "kb_read", "kb_write", "resolution_worked"}
    assert await events(actions.AGENT_MESSAGE_SENT) == []
    assert await events(actions.AGENT_SESSION_TURN_ENDED) == []


async def test_an_acp_agent_writes_a_resolution_and_reports_it_worked(
    clean_auth, vault_door, worker_sessions, gateway_sessions, relay_sessions, executor_sessions, executor
):
    async with acp_world(gateway_sessions, executor_sessions, relay_sessions, worker_sessions) as acp:
        use_door(caller_door(vault_app(executor_sessions), GATEWAY_TOKEN))  # vault_door puts the settings' door back
        acp.stub.policy = writes_up
        profile_id = await make_acp_profile(api_base=acp.stub.url)
        session_id = await make_session(acp.inventory.admin, profile_id, ASK, REPLY, backend="acp")
        await change(acp.inventory, session_id)
        await as_role("UPDATE agent_sessions SET ended_at = now() WHERE id = :id", {"id": session_id})
        before = await roles_of(session_id)
        settings = get_settings().model_copy(update={"gateway_session_key": TEST_KEY})
        driver = acp.driver()

        # The door refuses every opening: the relay opens an ACP profile's key, never the worker.
        writer = WriteUps(worker_sessions, settings, vault=refusing_door, drivers=lambda backend: driver)
        await writer.write_up(session_id)

        await assert_written_and_worked(session_id, before, calls=4)
        [started] = await events(actions.AGENT_SESSION_SANDBOX_STARTED)
        [ended] = await events(actions.AGENT_SESSION_SANDBOX_ENDED)
        assert started.result_detail == {"agent": "test"}
        assert ended.result_detail["reason"] == "closed"


async def test_nothing_worth_keeping(world):
    world.stub.script = [{"text": "There is nothing worth keeping."}]
    session_id = await due(world)

    await world.write_ups().write_up(session_id)

    [row] = await rows_of(session_id)
    assert (row.state, row.reason, row.entry_id, row.entry_version) == ("nothing_written", None, None, None)
    assert await everything(KbEntry) == []
    [ended] = await events(actions.AGENT_SESSION_WRITE_UP_ENDED)
    assert (ended.result, ended.result_detail["state"]) == ("success", "nothing_written")


async def _disable(world, session_id):
    await as_role("UPDATE users SET disabled_at = now() WHERE id = :id", {"id": world.inventory.admin})


async def _delete_profile(world, session_id):
    await as_role("DELETE FROM agent_profiles")


async def _spend(world, session_id):
    await as_role("UPDATE agent_messages SET input_tokens = 15, output_tokens = 5 WHERE role = 'assistant'")
    await as_role("UPDATE agent_profiles SET token_budget = 20")


async def _no_model(world, session_id):
    await as_role("UPDATE agent_profiles SET backend = 'acp', agent = 'test', model = NULL")


async def _nothing(world, session_id):
    pass


@pytest.mark.parametrize(
    ("reason", "arrange", "driver"),
    [
        ("person_disabled", _disable, "never asked"),
        ("profile_deleted", _delete_profile, "never asked"),
        ("backend_unavailable", _nothing, None),
        ("no_model", _no_model, "never asked"),
        ("token_budget", _spend, "never asked"),
    ],
)
async def test_without_a_model_to_ask_it_is_skipped(world, reason, arrange, driver):
    session_id = await due(world)
    await arrange(world, session_id)

    await world.write_ups(drivers=lambda backend: driver).write_up(session_id)

    [row] = await rows_of(session_id)
    assert (row.state, row.reason, row.attempt) == ("skipped", reason, 1)
    assert (row.input_tokens, row.output_tokens, row.cost_microusd) == (0, 0, None)
    assert world.stub.requests == []
    [ended] = await events(actions.AGENT_SESSION_WRITE_UP_ENDED)
    assert ended.result == "success"
    assert (ended.result_detail["state"], ended.result_detail["reason"]) == ("skipped", reason)


@dataclass
class Playing:
    """A driver that yields `items`: an event, an exception to raise, an async callable to await, or a number of
    seconds to sleep. It keeps the turns it was given and whether it was closed."""

    items: list = field(default_factory=list)
    turns: list = field(default_factory=list)
    closed: bool = False

    async def run_turn(self, turn):
        self.turns.append(turn)
        try:
            for item in self.items:
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, (int, float)):
                    await asyncio.sleep(item)
                elif callable(item):
                    await item()
                else:
                    yield item
        finally:
            self.closed = True


SAID = AgentSaid(text="Hm.", tool_calls=(), input_tokens=3, output_tokens=2, cost_microusd=40)


@pytest.mark.parametrize(
    ("items", "reason"),
    [
        ([SAID, TurnEnded("limit_reached", "model_calls")], "model_calls"),
        ([SAID, TurnEnded("limit_reached", "token_budget", end_session=True)], "token_budget"),
        ([SAID, RuntimeError("secret text")], "error"),
        ([SAID, 60], "timeout"),
    ],
)
async def test_a_failure_keeps_its_reason(world, monkeypatch, caplog, items, reason):
    if reason == "timeout":
        monkeypatch.setattr(write_ups, "SECONDS", 0.3)
    session_id = await due(world)
    before = await roles_of(session_id)
    driver = Playing(items)

    await world.write_ups(drivers=lambda backend: driver).write_up(session_id)

    [row] = await rows_of(session_id)
    assert (row.state, row.reason, row.attempt) == ("failed", reason, 1)
    assert (row.input_tokens, row.output_tokens, row.cost_microusd) == (3, 2, 40)
    assert driver.closed
    # A write-up never ends the session, and the transcript does not tell of it.
    assert await ended_at(session_id) is None
    assert await roles_of(session_id) == before
    assert "secret text" not in caplog.text
    [ended] = await events(actions.AGENT_SESSION_WRITE_UP_ENDED)
    assert (ended.result, ended.result_detail["reason"]) == ("failure", reason)


async def test_a_model_that_fails_and_a_vault_that_does_not_answer_fail_it(world):
    session_id = await due(world)
    world.stub.status = 401

    await world.write_ups().write_up(session_id)
    await as_role("UPDATE agent_write_ups SET finished_at = now() - interval '11 minutes'")
    await world.write_ups(vault=refusing_door).write_up(session_id)

    first, second = await rows_of(session_id)
    assert (first.state, first.attempt) == ("failed", 1)
    assert first.reason not in (None, "error")
    assert (second.state, second.reason, second.attempt) == ("failed", "vault_unavailable", 2)


async def test_the_turn_has_the_write_ups_limits_and_token(world):
    session_id = await due(world, timeout_seconds=7)
    driver = Playing([SAID])

    await world.write_ups(drivers=lambda backend: driver).write_up(session_id)

    [turn] = driver.turns
    assert (turn.profile.timeout_seconds, turn.max_model_calls) == (write_ups.SECONDS, write_ups.MODEL_CALLS)
    assert turn.session_token.split(".")[1] == "write_up"
    assert turn.transcript[-1][1:] == ("user", {"text": REQUEST, "from_platform": True})


async def test_a_proposal_in_a_write_up_is_refused(world):
    world.stub.script = [proposing("systemctl restart nginx"), {"text": DONE_TEXT}]
    session_id = await due(world)

    await world.write_ups().write_up(session_id)

    [row] = await rows_of(session_id)
    assert row.state == "nothing_written"
    assert "unknown_tool" in str(world.stub.requests[-1]["body"]["messages"][-1])
    assert len(await tool_calls()) == 1  # the change before it
    assert await as_role("SELECT count(*) FROM approvals") == 0


async def test_its_tokens_count_towards_the_session(world):
    world.stub.script = [{"text": "Nothing."}]
    session_id = await due(world)
    await as_role("UPDATE agent_messages SET input_tokens = 100, output_tokens = 50 WHERE role = 'assistant'")

    await world.write_ups().write_up(session_id)

    async with world.sessions() as db:
        assert await store.read_totals(db, session_id) == (111, 57, None)


async def test_an_ended_session_is_written_up(world):
    # Its messages are new: an ended session does not wait to be quiet.
    world.stub.policy = writes_up
    session_id = await due(world)
    await age(session_id, 0)
    await as_role("UPDATE agent_sessions SET ended_at = now() WHERE id = :id", {"id": session_id})

    await world.write_ups().write_up(session_id)

    [row] = await rows_of(session_id)
    assert (row.state, row.entry_version) == ("done", 1)


async def test_an_auditors_write_is_refused_and_nothing_is_stored(world):
    world.stub.script = [{"tool_calls": [{"name": "kb_write", "arguments": NEW}]}, {"text": "I may not write."}]
    session_id = await due(world, await make_person("auditor@example.com", "auditor"))

    await world.write_ups().write_up(session_id)

    [row] = await rows_of(session_id)
    assert (row.state, row.entry_id) == ("nothing_written", None)
    assert "not_allowed" in str(world.stub.requests[-1]["body"]["messages"][-1])
    assert await everything(KbEntry) == []


async def test_a_write_counts_whatever_ends_the_write_up_after_it(world):
    session_id = await due(world)
    world.stub.script = [{"tool_calls": [{"name": "kb_write", "arguments": NEW}]}, {"status": 500, "error": {}}]

    await world.write_ups().write_up(session_id)

    [row] = await rows_of(session_id)
    [entry] = await everything(KbEntry)
    assert (row.state, row.reason, row.entry_id, row.entry_version) == ("done", None, entry.id, 1)


async def test_an_entry_deleted_before_the_end_leaves_its_write_up_done(world):
    session_id = await due(world)

    async def record_a_write_of_an_entry_that_is_gone():
        await as_role(
            "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state, finished_at)"
            " VALUES (gen_random_uuid(), :session, 'kb_write',"
            " jsonb_build_object('entry_id', gen_random_uuid(), 'version', 1), 'platform_read', 'run', now())",
            {"session": session_id},
        )

    driver = Playing([SAID, record_a_write_of_an_entry_that_is_gone])
    await world.write_ups(drivers=lambda backend: driver).write_up(session_id)

    [row] = await rows_of(session_id)
    assert (row.state, row.entry_id, row.entry_version) == ("done", None, 1)
    assert len(await events(actions.AGENT_SESSION_WRITE_UP_ENDED)) == 1


async def test_a_cancelled_write_up_ends_as_interrupted_and_keeps_its_tokens(world):
    asked = AgentSaid(None, (ToolCallAsked("call_1", "kb_search", {}),), 3, 2, None)
    driver = Playing([SandboxStarted("test"), asked, 60])
    session_id = await due(world)

    task = asyncio.create_task(world.write_ups(drivers=lambda backend: driver).write_up(session_id))
    async with asyncio.timeout(10):
        while not [row for row in await rows_of(session_id) if row.input_tokens]:
            await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    [row] = await rows_of(session_id)
    assert (row.state, row.reason, row.input_tokens, row.output_tokens) == ("failed", "interrupted", 3, 2)
    assert driver.closed
    [ended] = await events(actions.AGENT_SESSION_SANDBOX_ENDED)
    assert ended.result_detail == {"agent": "test", "exit_code": None, "reason": "stopped"}


async def test_a_sandbox_that_ends_by_itself_is_audited_once(world):
    session_id = await due(world)
    driver = Playing([SandboxStarted("test"), SAID, SandboxEnded("test", 0, "closed")])

    await world.write_ups(drivers=lambda backend: driver).write_up(session_id)

    assert len(await events(actions.AGENT_SESSION_SANDBOX_STARTED)) == 1
    [ended] = await events(actions.AGENT_SESSION_SANDBOX_ENDED)
    assert ended.result_detail == {"agent": "test", "exit_code": 0, "reason": "closed"}


async def _busy(world, session_id):
    await age(session_id, 9)


async def _owed(world, session_id):
    await add_row(session_id, "user", {"text": "And now?"}, user_id=world.inventory.admin)
    await age(session_id)


async def _unchanged(world, session_id):
    await as_role("UPDATE tool_calls SET risk_class = 'server_read'")


async def _before_the_upgrade(world, session_id):
    await as_role("UPDATE agent_sessions SET summary_state = 'none'")


async def _running(world, session_id):
    await make_write_up(session_id)


async def _just_failed(world, session_id):
    await make_write_up(session_id, "failed", reason="error")


async def _another_changed_since(world, session_id):
    await make_write_up(session_id, "done")
    await due(world, name="another")


@pytest.mark.parametrize(
    "arrange",
    [_busy, _owed, _unchanged, _before_the_upgrade, _running, _just_failed, _another_changed_since],
)
async def test_a_session_that_is_not_due_is_left_alone(world, arrange):
    session_id = await due(world)
    await arrange(world, session_id)
    before = [row.id for row in await rows_of(session_id)]

    await world.write_ups().write_up(session_id)

    assert [row.id for row in await rows_of(session_id)] == before
    assert world.stub.requests == []
    assert await events(actions.AGENT_SESSION_WRITE_UP_ENDED) == []


async def test_another_sessions_change_does_not_reset_the_attempts(world):
    session_id = await due(world)
    await make_write_up(session_id, "failed", 1)
    await due(world, name="another")

    async with world.sessions() as db:
        assert await store.next_attempt(db, session_id) == 2


@asynccontextmanager
async def turn_lock_held(session_id: UUID):
    async with owner_session() as holder:
        key = {"key": LOCK_CLASS, "id": str(session_id)}
        await holder.execute(text("SELECT pg_advisory_lock(:key, hashtext(:id))"), key)
        yield
        await holder.execute(text("SELECT pg_advisory_unlock_all()"))


async def test_a_session_whose_turn_lock_is_held_is_left_alone(world):
    world.stub.script = [{"text": "Nothing."}]
    session_id = await due(world)

    async with turn_lock_held(session_id):
        await asyncio.wait_for(world.write_ups().write_up(session_id), 5)
    assert await rows_of(session_id) == []

    # Freed, it is written up, and the write-up frees it again.
    await world.write_ups().write_up(session_id)
    assert len(await rows_of(session_id)) == 1
    held = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = :key"
    assert await as_role(held, {"key": LOCK_CLASS}) == 0


@pytest.mark.parametrize(
    ("rows", "attempt"),
    [
        ([], 1),
        ([("failed", 1, 1)], 2),
        ([("failed", 1, -1)], 1),  # before the last change
        ([("stopped", 1, 1)], 1),
        ([("failed", 1, 1), ("stopped", 2, 2)], 1),
    ],
)
async def test_only_a_failure_since_the_last_change_makes_a_second_attempt(world, rows, attempt):
    session_id = await due(world)
    for state, number, minutes in rows:
        row_id = await make_write_up(session_id, state, number)
        await as_role(
            "UPDATE agent_write_ups SET started_at = now() + make_interval(mins => :minutes) WHERE id = :id",
            {"id": row_id, "minutes": minutes},
        )

    async with world.sessions() as db:
        assert await store.next_attempt(db, session_id) == attempt


async def test_the_session_is_told_when_it_begins_and_ends(world):
    told = []

    class Told:
        async def changed(self, session_id):
            told.append((session_id, [row.state for row in await rows_of(session_id)]))

    world.stub.script = [{"text": "Nothing."}]
    session_id = await due(world)

    await world.write_ups(live=Told()).write_up(session_id)

    assert told == [(session_id, ["running"]), (session_id, ["nothing_written"])]


async def finished(writer: WriteUps) -> None:
    """The write-ups that run here have ended."""
    async with asyncio.timeout(20):
        while writer.running:
            await asyncio.sleep(0.02)


async def passed(writer: WriteUps) -> None:
    """One pass, and the write-ups it started have ended."""
    await writer.run_pass()
    await finished(writer)


async def states_of(session_id: UUID) -> list[tuple[str, str | None, int]]:
    return [(row.state, row.reason, row.attempt) for row in await rows_of(session_id)]


async def spent(session_id: UUID) -> None:
    """The session's running write-up has had an answer of its model."""
    async with asyncio.timeout(10):
        while not [row for row in await rows_of(session_id) if row.state == "running" and row.input_tokens]:
            await asyncio.sleep(0.02)


async def failed_ago(session_id: UUID, minutes: int) -> None:
    await as_role(
        "UPDATE agent_write_ups SET finished_at = now() - make_interval(mins => :minutes) WHERE session_id = :id",
        {"id": session_id, "minutes": minutes},
    )


async def test_a_quiet_session_is_written_up_and_a_busy_one_waits(world):
    driver = Playing([SAID])
    writer = world.write_ups(drivers=lambda backend: driver)
    session_id = await due(world)

    await age(session_id, 9)
    await passed(writer)
    assert await rows_of(session_id) == []

    await age(session_id, 11)
    await passed(writer)
    assert await states_of(session_id) == [("nothing_written", None, 1)]

    await passed(writer)
    assert len(await rows_of(session_id)) == 1


async def test_an_ended_session_does_not_wait(world):
    session_id = await due(world)
    await age(session_id, 0)
    await as_role("UPDATE agent_sessions SET ended_at = now() WHERE id = :id", {"id": session_id})

    await passed(world.write_ups(drivers=lambda backend: Playing([SAID])))

    assert await states_of(session_id) == [("nothing_written", None, 1)]


async def test_at_most_two_run_at_once(world):
    go_on = asyncio.Event()
    driver = Playing([SAID, go_on.wait])
    writer = world.write_ups(drivers=lambda backend: driver)
    # The oldest change goes first, whichever session began first.
    third, second, first = [await due(world, name=f"profile {n}") for n in range(3)]
    for session_id, minutes in ((third, 20), (second, 30), (first, 40)):
        await as_role(
            "UPDATE tool_calls SET finished_at = now() - make_interval(mins => :minutes) WHERE session_id = :id",
            {"id": session_id, "minutes": minutes},
        )

    await writer.run_pass()
    assert list(writer.running) == [first, second]
    await spent(first)
    await spent(second)
    await writer.run_pass()
    assert list(writer.running) == [first, second]
    assert await rows_of(third) == []

    go_on.set()
    await finished(writer)
    await passed(writer)
    assert await states_of(third) == [("nothing_written", None, 1)]
    assert [turn.session_id for turn in driver.turns][2:] == [third]


async def test_a_message_stops_the_write_up_and_its_turn_runs(world):
    driver = Playing([SAID, 60])
    writer = world.write_ups(drivers=lambda backend: driver)
    runner = Runner(world.sessions, world.settings, vault=lambda: world.vault)
    runner.before_turn = writer.stop
    world.stub.script = [{"text": "It is up."}]
    session_id = await due(world)
    await writer.run_pass()
    await spent(session_id)

    await add_row(session_id, "user", {"text": "And now?"}, user_id=world.inventory.admin)
    await runner.offer(session_id)
    async with asyncio.timeout(20):
        await runner.running[session_id]

    assert await states_of(session_id) == [("stopped", None, 1)]
    assert driver.closed
    assert (await roles_of(session_id))[-1] == ("assistant", {"text": "It is up.", "tool_calls": []})
    [ended] = await events(actions.AGENT_SESSION_WRITE_UP_ENDED)
    assert (ended.result_detail["state"], ended.result_detail["input_tokens"]) == ("stopped", 3)

    driver.items = [SAID]
    await passed(writer)
    assert len(await rows_of(session_id)) == 1  # not quiet yet
    await age(session_id)
    await passed(writer)
    assert await states_of(session_id) == [("stopped", None, 1), ("nothing_written", None, 1)]


async def test_a_message_does_not_wait_for_a_free_slot_to_stop_the_write_up(world):
    writer = world.write_ups(drivers=lambda backend: Playing([SAID, 60]))
    runner = Runner(world.sessions, world.settings.model_copy(update={"agent_max_turns": 1}))
    runner.before_turn = writer.stop
    session_id = await due(world)
    await writer.run_pass()
    await spent(session_id)

    async with runner._slots:
        await runner.offer(session_id)
        await finished(writer)
        await runner.close()

    assert await states_of(session_id) == [("stopped", None, 1)]


async def test_a_message_taken_by_another_worker_stops_it(world, monkeypatch):
    monkeypatch.setattr(write_ups, "POLL", 0.05)
    writer = world.write_ups(drivers=lambda backend: Playing([SAID, 60]))
    session_id = await due(world)
    await writer.run_pass()
    await spent(session_id)
    await asyncio.sleep(0.3)
    assert session_id in writer.running  # with nothing owed it goes on

    await add_row(session_id, "user", {"text": "And now?"}, user_id=world.inventory.admin)
    await finished(writer)

    assert await states_of(session_id) == [("stopped", None, 1)]


async def test_a_second_stop_does_not_cut_the_end_short(world):
    """The driver closes slowly, as a sandbox does: the end is still written before anyone is told it ended."""
    closed = asyncio.Event()

    class ClosingSlowly:
        async def run_turn(self, turn):
            try:
                yield SAID
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.3)
                closed.set()

    writer = world.write_ups(drivers=lambda backend: ClosingSlowly())
    session_id = await due(world)
    await writer.run_pass()
    await spent(session_id)

    waiting = asyncio.create_task(writer.stop(session_id))
    await asyncio.sleep(0.1)
    waiting.cancel()  # the turn that waited for it is stopped
    await writer.stop(session_id)

    assert closed.is_set()
    assert await states_of(session_id) == [("stopped", None, 1)]
    assert (writer.running, writer._stopped, writer._ending) == ({}, set(), set())


async def test_closing_leaves_an_interrupted_write_up_to_try_again(world):
    driver = Playing([SAID, 60])
    writer = world.write_ups(drivers=lambda backend: driver)
    session_id = await due(world)
    await writer.run_pass()
    await spent(session_id)

    await writer.close()

    assert await states_of(session_id) == [("failed", "interrupted", 1)]
    assert driver.closed
    await writer.stop(session_id)  # nothing runs: nothing to do


async def test_a_failure_is_tried_once_more_after_ten_minutes_and_then_stays_failed(world):
    writer = world.write_ups(drivers=lambda backend: Playing([RuntimeError("no")]))
    session_id = await due(world)

    await passed(writer)
    await failed_ago(session_id, 9)
    await passed(writer)
    assert await states_of(session_id) == [("failed", "error", 1)]

    await failed_ago(session_id, 11)
    await passed(writer)
    assert await states_of(session_id) == [("failed", "error", 1), ("failed", "error", 2)]

    await failed_ago(session_id, 11)
    await passed(writer)
    assert len(await rows_of(session_id)) == 2


async def test_a_change_after_a_write_up_updates_the_same_resolution(world):
    world.stub.policy = writes_up
    writer = world.write_ups()
    session_id = await due(world)
    await passed(writer)
    [entry] = await everything(KbEntry)

    await change(world.inventory, session_id)
    update = {"entry_id": str(entry.id), "base_version": 1, "body": BODY + " and the log"}
    world.stub.requests.clear()
    world.stub.script = [
        {"tool_calls": [{"name": "kb_write", "arguments": NEW}]},
        {"tool_calls": [{"name": "kb_write", "arguments": update}]},
        {"text": DONE_TEXT},
    ]
    await passed(writer)

    refused = str(world.stub.requests[1]["body"]["messages"][-1])
    assert "resolution_exists" in refused and str(entry.id) in refused
    first, second = await rows_of(session_id)
    assert (first.state, first.entry_id, first.entry_version) == ("done", entry.id, 1)
    assert (second.state, second.entry_id, second.entry_version, second.attempt) == ("done", entry.id, 2, 1)
    assert [row.id for row in await everything(KbEntry)] == [entry.id]
    assert sorted(version.number for version in await everything(KbVersion)) == [1, 2]
    assert len(await everything(KbEntryCommand)) == 2


async def test_a_write_up_left_by_a_restart_is_tried_again(world):
    writer = world.write_ups(drivers=lambda backend: Playing([SAID]))
    session_id = await due(world)
    await make_write_up(session_id)

    async with turn_lock_held(session_id):  # its worker still runs
        await passed(writer)
        assert await states_of(session_id) == [("running", None, 1)]

    await passed(writer)
    assert await states_of(session_id) == [("failed", "interrupted", 1)]
    [ended] = await events(actions.AGENT_SESSION_WRITE_UP_ENDED)
    assert (ended.result, ended.result_detail["reason"]) == ("failure", "interrupted")

    await failed_ago(session_id, 11)
    await passed(writer)
    assert await states_of(session_id) == [("failed", "interrupted", 1), ("nothing_written", None, 2)]


async def test_a_pass_leaves_its_own_running_write_up_alone(world):
    writer = world.write_ups(drivers=lambda backend: Playing([SAID, 60]))
    session_id = await due(world)
    await writer.run_pass()
    await spent(session_id)

    await writer.run_pass()

    assert await states_of(session_id) == [("running", None, 1)]
    await writer.close()


async def test_sessions_that_ended_before_the_upgrade_get_none(world):
    session_id = await due(world)
    await as_role(
        "UPDATE agent_sessions SET ended_at = now(), summary_state = 'none' WHERE id = :id", {"id": session_id}
    )

    await passed(world.write_ups(drivers=lambda backend: Playing([SAID])))

    assert await rows_of(session_id) == []


async def test_the_loop_outlives_a_database_error(world, monkeypatch, caplog):
    writer = world.write_ups(drivers=lambda backend: Playing([SAID]))
    session_id = await due(world)
    run_pass, passes = writer.run_pass, []

    async def failing_once():
        passes.append(1)
        if len(passes) == 1:
            raise OperationalError("SELECT secret", {}, Exception("secret text"))
        await run_pass()

    monkeypatch.setattr(writer, "run_pass", failing_once)
    loop = asyncio.create_task(writer.run(every=0.05))
    async with asyncio.timeout(20):
        while await states_of(session_id) != [("nothing_written", None, 1)]:
            await asyncio.sleep(0.05)
    assert not loop.done()
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)

    assert "OperationalError" in caplog.text
    assert "secret" not in caplog.text


async def test_an_error_outside_the_driver_is_logged_by_its_class(world, monkeypatch, caplog):
    async def broken(*args):
        raise OperationalError("SELECT secret", {}, Exception("secret text"))

    monkeypatch.setattr(store, "read_session", broken)
    writer = world.write_ups(drivers=lambda backend: Playing([SAID]))
    session_id = await due(world)

    await passed(writer)

    assert f"write-up failed session={session_id} (OperationalError)" in caplog.text
    assert "secret" not in caplog.text
