"""The worker's runner, as the worker's role, against the model stub, the real gateway with the executor and the vault
door seen with the worker's token: it answers an owed turn and writes each step to the transcript with its audit event,
leaves alone a turn that is not owed or that another worker holds, and ends a turn or the session with a note when a
check, the vault, a limit or a stop says so."""

import asyncio
import time

import pytest
from agents_helpers import add_row, make_profile, make_session, transcript_of
from approvals_helpers import as_role
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import TEST_KEY, fake_server_in, gateway_with_executor, make_inventory, make_person
from model_stub import ModelStub
from sqlalchemy import select, text
from vault_door_helpers import AGENT_TOKEN, caller_door, refusing_door, vault_app

from app.agents import actions
from app.agents.models import AgentSession, ToolCall
from app.agents.worker.runner import LOCK_CLASS, Runner
from app.approvals.models import Approval
from app.core.config import get_settings
from app.vault.door import use_door

ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
ASK = ("user", {"text": "How are the servers?"})
LIST_SERVERS = {"tool_calls": [{"name": "list_servers", "arguments": {}}]}


def proposing(command: str) -> dict:
    return {"tool_calls": [{"name": "run_command", "arguments": {**ASKED, "servers": ["app-1"], "command": command}}]}


@pytest.fixture
async def world(clean_auth, worker_sessions, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    use_door(caller_door(vault_app(executor_sessions), AGENT_TOKEN))
    try:
        async with ModelStub() as stub, gateway_with_executor(gateway_sessions, executor_sessions) as url:
            settings = get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})
            yield stub, inventory, Runner(worker_sessions, settings)
    finally:
        use_door(None)


async def owed(world, *rows, **profile) -> object:
    """An admin's session on a new profile at the stub, with a provider key unless told, owed its turn: the person's
    message, then `rows`."""
    stub, inventory, _ = world
    profile_id = await make_profile(api_base=stub.url, **{"key": "sk-provider", **profile})
    return await make_session(inventory.admin, profile_id, ASK, *rows)


async def roles_of(session_id) -> list[tuple[str, dict]]:
    return [(row.role, row.content) for row in await transcript_of(session_id)]


async def notes_of(session_id) -> list[dict]:
    return [content for role, content in await roles_of(session_id) if role == "system"]


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list((await session.scalars(select(ToolCall).order_by(ToolCall.created_at))).all())


async def ended_at(session_id):
    async with owner_session() as session:
        return (await session.get(AgentSession, session_id)).ended_at


async def pending(timeout: float = 20) -> Approval:
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            rows = list((await session.scalars(select(Approval).where(Approval.state == "pending"))).all())
        if rows or time.monotonic() > deadline:
            [row] = rows
            return row
        await asyncio.sleep(0.1)


async def test_an_owed_turn_is_answered_and_each_step_written_with_its_event(world):
    stub, _, runner = world
    stub.script = [LIST_SERVERS, {"text": "All is well."}]
    session_id = await owed(world)

    await runner.run_turn(session_id)

    rows = (await transcript_of(session_id))[1:]
    assert [row.role for row in rows] == ["assistant", "tool", "assistant"]
    said, answered, replied = rows
    [asked] = said.content["tool_calls"]
    assert asked["name"] == "list_servers" and asked["arguments"] == {}
    assert said.content["text"] is None
    assert (said.input_tokens, said.output_tokens, said.cost_microusd) == (11, 7, None)
    [call] = await tool_calls()
    assert answered.tool_call_id == call.id
    assert answered.content["call_id"] == asked["id"]
    assert (answered.content["tool"], answered.content["is_error"]) == ("list_servers", False)
    assert "servers" in answered.content["answer"]
    assert len(answered.content["nonce"]) == 16
    assert answered.input_tokens is None
    assert replied.content == {"text": "All is well.", "tool_calls": []}
    sent = await events(actions.AGENT_MESSAGE_SENT)
    assert [event.result_detail for event in sent] == [
        {"seq": said.seq, "input_tokens": 11, "output_tokens": 7, "cost_microusd": None, "tool_calls": 1},
        {"seq": replied.seq, "input_tokens": 11, "output_tokens": 7, "cost_microusd": None, "tool_calls": 0},
    ]
    event = sent[0]
    assert (event.actor_type, event.actor_id, event.actor_name) == ("agent", str(session_id), "probe")
    assert event.on_behalf_of_name == "admin@example.com"
    assert (event.target_type, event.target_id, event.target_name) == (
        "agent_session",
        str(session_id),
        "How are the servers?",
    )
    assert event.context == {"agent_session_id": str(session_id)}
    assert "All is well" not in str([e.result_detail for e in sent])
    assert [request["authorization"] for request in stub.requests] == ["Bearer sk-provider"] * 2
    assert await events(actions.AGENT_SESSION_TURN_ENDED) == []


async def test_a_session_that_is_not_owed_is_left_alone(world):
    stub, _, runner = world
    session_id = await owed(world, ("assistant", {"text": "Hello.", "tool_calls": []}))

    await runner.run_turn(session_id)

    assert len(await transcript_of(session_id)) == 2
    assert stub.requests == []


async def test_an_ended_session_is_left_alone(world):
    stub, _, runner = world
    session_id = await owed(world)
    await as_role("UPDATE agent_sessions SET ended_at = now() WHERE id = :id", {"id": session_id})

    await runner.run_turn(session_id)

    assert len(await transcript_of(session_id)) == 1
    assert stub.requests == []


async def test_a_turn_whose_lock_is_held_elsewhere_is_left_alone(world, worker_sessions):
    stub, _, _ = world
    session_id = await owed(world)
    other = Runner(worker_sessions, world[2].settings)

    async with owner_session() as holder:
        lock = "SELECT pg_advisory_lock(:key, hashtext(:id))"
        await holder.execute(text(lock), {"key": LOCK_CLASS, "id": str(session_id)})
        await asyncio.wait_for(other.run_turn(session_id), 5)
        await holder.execute(text("SELECT pg_advisory_unlock_all()"))

    assert len(await transcript_of(session_id)) == 1
    assert stub.requests == []


async def test_a_started_turn_fails_as_interrupted_and_proposes_nothing(world):
    stub, _, runner = world
    call = {"id": "call_1", "name": "run_command", "arguments": {**ASKED, "servers": ["app-1"], "command": "uptime"}}
    session_id = await owed(world, ("assistant", {"text": None, "tool_calls": [call]}))

    await runner.run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "turn_failed", "reason": "interrupted"}]
    assert stub.requests == []
    assert await tool_calls() == []
    [ended] = await events(actions.AGENT_SESSION_TURN_ENDED)
    assert ended.result == "failure"
    assert ended.result_detail == {"outcome": "turn_failed", "reason": "interrupted"}


async def test_a_stop_already_asked_for_stops_the_turn(world):
    stub, inventory, runner = world
    session_id = await owed(world, ("system", {"event": "stop_requested", "by": str(inventory.admin)}))

    await runner.run_turn(session_id)

    assert (await notes_of(session_id))[-1] == {"event": "turn_stopped", "reason": None}
    assert stub.requests == []
    [ended] = await events(actions.AGENT_SESSION_TURN_ENDED)
    assert (ended.result, ended.result_detail) == ("success", {"outcome": "turn_stopped", "reason": None})


async def test_a_disabled_person_ends_the_session(world):
    stub, _, runner = world
    person = await make_person("gone@example.com", disabled=True)
    session_id = await make_session(person, await make_profile(api_base=stub.url), ASK)

    await runner.run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "session_ended", "reason": "person_disabled"}]
    assert await ended_at(session_id) is not None
    [ended] = await events(actions.AGENT_SESSION_ENDED)
    assert ended.result_detail == {
        "reason": "person_disabled",
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_microusd": None,
    }
    assert ended.on_behalf_of_name == "gone@example.com"
    assert await events(actions.AGENT_SESSION_TURN_ENDED) == []
    assert stub.requests == []


async def test_a_deleted_profile_ends_the_session(world):
    stub, inventory, runner = world
    profile_id = await make_profile(api_base=stub.url)
    session_id = await make_session(inventory.admin, profile_id, ASK)
    await as_role("DELETE FROM agent_profiles WHERE id = :id", {"id": profile_id})

    await runner.run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "session_ended", "reason": "profile_deleted"}]
    assert await ended_at(session_id) is not None
    assert len(await events(actions.AGENT_SESSION_ENDED)) == 1


async def test_a_backend_with_no_driver_fails_the_turn(world):
    _, inventory, runner = world
    profile_id = await as_role(
        "INSERT INTO agent_profiles (id, name, backend, launch_command)"
        " VALUES (gen_random_uuid(), 'acp agent', 'acp', 'agent --acp') RETURNING id"
    )
    session_id = await make_session(inventory.admin, profile_id, ASK, backend="acp")

    await runner.run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "turn_failed", "reason": "backend_unavailable"}]
    assert await ended_at(session_id) is None


async def test_a_vault_that_does_not_answer_fails_the_turn(world):
    stub, _, runner = world
    session_id = await owed(world, key="sk-provider")
    use_door(refusing_door())

    await runner.run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "turn_failed", "reason": "vault_unavailable"}]
    assert stub.requests == []


async def test_a_profile_with_no_key_sends_none(world):
    stub, _, runner = world
    stub.script = [{"text": "Hello."}]
    # LiteLLM's openai provider sends no request without a key; hosted_vllm does. The door is never asked.
    session_id = await owed(world, model="hosted_vllm/megoo-stub", key=None)
    use_door(refusing_door())

    await runner.run_turn(session_id)

    [request] = stub.requests
    assert request["authorization"] in (None, "Bearer fake-api-key")
    assert (await roles_of(session_id))[-1] == ("assistant", {"text": "Hello.", "tool_calls": []})


async def test_the_token_budget_ends_the_turn_then_the_session(world):
    stub, _, runner = world
    stub.script = [LIST_SERVERS, {"text": "Hello."}]
    session_id = await owed(world, token_budget=20)

    await runner.run_turn(session_id)

    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "assistant", "tool", "assistant", "system", "system"]
    assert [content for _, content in roles[-2:]] == [
        {"event": "limit_reached", "reason": "token_budget"},
        {"event": "session_ended", "reason": "token_budget"},
    ]
    assert await ended_at(session_id) is not None
    [turn_ended] = await events(actions.AGENT_SESSION_TURN_ENDED)
    assert turn_ended.result_detail == {"outcome": "limit_reached", "reason": "token_budget"}
    [ended] = await events(actions.AGENT_SESSION_ENDED)
    totals = {"input_tokens": 22, "output_tokens": 14, "cost_microusd": None}
    assert ended.result_detail == {"reason": "token_budget", **totals}


async def test_a_stop_while_a_proposal_waits_withdraws_it(world):
    stub, _, runner = world
    stub.script = [proposing("echo x")]
    session_id = await owed(world)

    await runner.offer(session_id)
    await pending()
    await runner.stop(session_id)

    assert (await notes_of(session_id))[-1] == {"event": "turn_stopped", "reason": None}
    assert session_id not in runner.running
    deadline = time.monotonic() + 10
    while (call := (await tool_calls())[0]).state == "pending" and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    assert (call.state, call.detail) == ("failed", "caller_gone")
    [ended] = await events(actions.AGENT_SESSION_TURN_ENDED)
    assert ended.result_detail == {"outcome": "turn_stopped", "reason": None}


async def test_close_cancels_a_turn_and_writes_nothing(world):
    stub, _, runner = world
    stub.script = [proposing("echo y")]
    session_id = await owed(world)

    await runner.offer(session_id)
    await pending()
    await runner.close()

    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]
    assert runner.running == {}


async def test_an_unexpected_error_fails_the_turn(world, worker_sessions):
    _, _, runner = world
    session_id = await owed(world)

    class Broken:
        async def run_turn(self, turn):
            raise RuntimeError("secret text")
            yield

    broken = Runner(worker_sessions, runner.settings, drivers=lambda backend: Broken())
    await broken.run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "turn_failed", "reason": "error"}]


async def test_add_row_keeps_the_owed_turn(world):
    # A message of the person's own after a reply owes a new turn.
    stub, inventory, runner = world
    stub.script = [{"text": "Hi."}]
    session_id = await owed(world, ("assistant", {"text": "Hello.", "tool_calls": []}))
    await add_row(session_id, "user", {"text": "And now?"}, user_id=inventory.admin)

    await runner.run_turn(session_id)

    assert (await roles_of(session_id))[-1] == ("assistant", {"text": "Hi.", "tool_calls": []})
