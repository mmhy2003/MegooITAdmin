"""The worker's runner, as the worker's role, against the model stub, the real gateway with the executor and the vault
door seen with the worker's token: it answers an owed turn and writes each step to the transcript with its audit event,
leaves alone a turn that is not owed or that another worker holds, and ends a turn or the session with a note when a
check, the vault, a limit or a stop says so. Before the model is asked, what recall finds for the message is stored and
goes into the prompt."""

import asyncio
import json
import time

import pytest
from agents_helpers import (
    ASK,
    ASKED,
    LIST_SERVERS,
    add_row,
    ended_at,
    make_profile,
    make_session,
    notes_of,
    owed,
    pending,
    proposing,
    roles_of,
    tool_calls,
    transcript_of,
)
from approvals_helpers import as_role
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import TEST_KEY, fake_server_in, gateway_with_executor, make_inventory, make_person
from kb_helpers import draft, person_author, save_as
from model_stub import ModelStub
from sqlalchemy import text
from valkey.exceptions import ValkeyError
from vault_door_helpers import AGENT_TOKEN, caller_door, refusing_door, vault_app

from app.agents import actions, live
from app.agents.live import Live
from app.agents.prompt import knowledge_block
from app.agents.worker import knowledge
from app.agents.worker.lock import LOCK_CLASS
from app.agents.worker.runner import Runner
from app.auth.models import User
from app.core.config import get_settings
from app.core.valkey import valkey_client
from app.kb import service
from app.vault.door import use_door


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
        "INSERT INTO agent_profiles (id, name, backend, agent)"
        " VALUES (gen_random_uuid(), 'acp agent', 'acp', 'agent --acp') RETURNING id"
    )
    session_id = await make_session(inventory.admin, profile_id, ASK, backend="acp")
    driverless = Runner(runner.sessions, runner.settings, drivers=lambda backend: None)

    await driverless.run_turn(session_id)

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


@pytest.fixture
async def client():
    client = valkey_client()
    yield client
    await client.aclose()


@pytest.fixture
async def listen(client):
    """Subscribes to a session's channel; `received()` answers the messages published on it so far, decoded."""
    pubsubs = []

    async def subscribe(session_id):
        pubsub = client.pubsub()
        pubsubs.append(pubsub)
        await pubsub.subscribe(live.channel(session_id))
        await pubsub.get_message(timeout=1.0)  # the subscribe confirmation

        async def received(wait: float = 0.3) -> list[dict]:
            messages = []
            while (message := await pubsub.get_message(ignore_subscribe_messages=True, timeout=wait)) is not None:
                messages.append(json.loads(message["data"]))
            return messages

        return received

    yield subscribe
    for pubsub in pubsubs:
        await pubsub.aclose()


def live_runner(world, worker_sessions, client) -> Runner:
    return Runner(worker_sessions, world[2].settings, live=Live(client))


def kinds(messages: list[dict]) -> list[str]:
    return [message["type"] for message in messages]


async def test_the_reply_is_published_as_it_is_written_before_its_row(world, worker_sessions, client, listen):
    stub = world[0]
    stub.script = [{"text": "The disk is fine."}]
    session_id = await owed(world)
    received = await listen(session_id)

    await live_runner(world, worker_sessions, client).run_turn(session_id)

    messages = await received()
    *texts, changed = messages
    assert texts and kinds(texts) == ["text"] * len(texts)
    assert "".join(message["text"] for message in texts) == "The disk is fine."
    assert changed == {"v": 1, "type": "changed"}
    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]
    assert len(await events(actions.AGENT_MESSAGE_SENT)) == 1


async def test_one_changed_follows_each_row_and_note(world, worker_sessions, client, listen):
    stub = world[0]
    stub.script = [LIST_SERVERS, {"text": "Hello.", "pieces": ["Hello."]}]
    session_id = await owed(world)
    received = await listen(session_id)
    runner = live_runner(world, worker_sessions, client)

    await runner.run_turn(session_id)
    await add_row(session_id, "user", {"text": "And now?"}, user_id=world[1].admin)
    await add_row(session_id, "system", {"event": "stop_requested", "by": str(world[1].admin)})
    await runner.run_turn(session_id)

    # The assistant row, the tool row, the reply's text then its row; then the turn_stopped note.
    assert kinds(await received()) == ["changed", "changed", "text", "changed", "changed"]


async def test_a_piece_writes_no_row_and_no_event(world, worker_sessions, client, listen):
    stub = world[0]
    stub.script = [{"text": "One two three four five.", "piece_delay": 0.15}]
    session_id = await owed(world)
    received = await listen(session_id)

    await live_runner(world, worker_sessions, client).run_turn(session_id)

    assert kinds(await received()).count("text") > 1
    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]
    assert len(await events(actions.AGENT_MESSAGE_SENT)) == 1


async def test_a_live_that_fails_to_publish_changes_no_row_and_no_event(world, worker_sessions):
    stub = world[0]
    stub.script = [LIST_SERVERS, {"text": "All is well."}]
    session_id = await owed(world)

    class FailingClient:
        async def publish(self, channel, data):
            raise ValkeyError("down")

    await Runner(worker_sessions, world[2].settings, live=Live(FailingClient())).run_turn(session_id)

    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant", "tool", "assistant"]
    assert len(await events(actions.AGENT_MESSAGE_SENT)) == 2


async def test_a_runner_without_live_still_runs_a_turn(world, listen):
    stub, _, runner = world
    stub.script = [{"text": "All is well."}]
    session_id = await owed(world)
    received = await listen(session_id)

    await runner.run_turn(session_id)

    assert (await roles_of(session_id))[-1] == ("assistant", {"text": "All is well.", "tool_calls": []})
    assert await received() == []


ENTRY = {
    "entry_id": "6f1c0000-0000-0000-0000-000000000002",
    "version": 1,
    "type": "resolution",
    "title": "Disk full",
    "state": "unreviewed",
    "group": "staging",
    "servers": ["app-1"],
    "text": "Remove the old logs.",
    "note": "No person has checked this entry.",
}


class Recall:
    """Stands in for knowledge.ask: answers `entries`, and keeps the session and transcript of each call."""

    def __init__(self, entries: list[dict] | None) -> None:
        self.entries = entries
        self.asked: list[tuple] = []

    async def __call__(self, settings, session_id, transcript) -> list[dict] | None:
        self.asked.append((session_id, transcript))
        return self.entries


def recalling(world, recall: Recall, **over) -> Runner:
    return Runner(world[2].sessions, world[2].settings, recall=recall, **over)


async def test_the_answer_of_recall_is_stored_and_reaches_the_model(world, client, listen):
    stub = world[0]
    stub.script = [LIST_SERVERS, {"text": "All is well.", "pieces": ["All is well."]}]
    session_id = await owed(world)
    received = await listen(session_id)
    recall = Recall([ENTRY])

    await recalling(world, recall, live=Live(client)).run_turn(session_id)

    [(asked_for, transcript)] = recall.asked
    assert asked_for == session_id
    assert [(role, content) for _, role, content in transcript] == [ASK]
    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "system", "assistant", "tool", "assistant"]
    given = roles[1][1]
    assert given == {"event": "knowledge_given", "reason": None, "nonce": given["nonce"], "entries": [ENTRY]}
    assert len(given["nonce"]) == 16
    message = {"role": "user", "content": ASK[1]["text"] + "\n\n" + knowledge_block(given)}
    assert [request["body"]["messages"][1] for request in stub.requests] == [message] * 2
    assert kinds(await received()) == ["changed", "changed", "changed", "text", "changed"]


@pytest.mark.parametrize("down", [False, True])
async def test_a_turn_goes_on_when_recall_fails(world, down, monkeypatch):
    # recall gives None; and the real ask, whose gateway takes too long, does as well.
    stub, _, runner = world
    stub.script = [{"text": "All is well."}]
    session_id = await owed(world)
    if down:
        monkeypatch.setattr(knowledge, "RECALL_SECONDS", 0)
    else:
        runner = recalling(world, Recall(None))

    await runner.run_turn(session_id)

    assert await roles_of(session_id) == [ASK, ("assistant", {"text": "All is well.", "tool_calls": []})]


async def test_nothing_found_stores_no_row(world):
    stub = world[0]
    stub.script = [{"text": "All is well."}]
    session_id = await owed(world)
    recall = Recall([])

    await recalling(world, recall).run_turn(session_id)

    assert len(recall.asked) == 1
    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]
    assert stub.requests[0]["body"]["messages"][1:] == [{"role": "user", "content": ASK[1]["text"]}]


async def test_a_message_is_looked_up_once(world):
    # A worker that stopped after the row and before the model leaves the turn owed: the row is used again. The
    # person's next message is looked up by itself.
    stub, inventory, _ = world
    stub.script = [{"text": "All is well."}, {"text": "Still well."}]
    given = {"event": "knowledge_given", "reason": None, "nonce": "f1f1f1f1f1f1f1f1", "entries": [ENTRY]}
    session_id = await owed(world, ("system", given))
    recall = Recall([ENTRY | {"version": 2}])
    runner = recalling(world, recall)

    await runner.run_turn(session_id)

    assert recall.asked == []
    stored = (await roles_of(session_id))[1][1]
    assert stored == given
    assert stub.requests[0]["body"]["messages"][1]["content"].endswith(knowledge_block(stored))

    await add_row(session_id, "user", {"text": "And now?"}, user_id=inventory.admin)
    await runner.run_turn(session_id)

    assert len(recall.asked) == 1
    assert [role for role, _ in await roles_of(session_id)] == ["user", "system", "assistant"] * 2


async def test_the_real_recall_gives_an_agent_an_earlier_fix(world, executor_sessions):
    stub, inventory, runner = world
    stub.script = [{"text": "I will remove the old logs."}]
    async with owner_session() as session:
        author = await person_author(await session.get(User, inventory.owner))
    app = vault_app(executor_sessions)
    use_door(caller_door(app))
    fix = draft(title="Disk full", body="ENOSPC: remove the old logs.")
    entry = (await save_as(author, service.create, None, "resolution", fix)).entry
    use_door(caller_door(app, AGENT_TOKEN))
    profile_id = await make_profile(api_base=stub.url, key="sk-provider")
    session_id = await make_session(inventory.admin, profile_id, ("user", {"text": "app-1 says ENOSPC"}))

    await runner.run_turn(session_id)

    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "system", "assistant"]
    [given] = roles[1][1]["entries"]
    assert (given["entry_id"], given["version"], given["text"]) == (str(entry.id), 1, "ENOSPC: remove the old logs.")
    assert knowledge_block(roles[1][1]) in stub.requests[0]["body"]["messages"][1]["content"]
    # The worker's own call is recorded for the session, with no audit event for the row.
    ran = [event for event in await events("tool_call.run") if event.result_detail["tool"] == "recall"]
    assert [event.context["agent_session_id"] for event in ran] == [str(session_id)]
