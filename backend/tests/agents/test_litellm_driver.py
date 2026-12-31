"""The LiteLLM driver against the model stub and the real gateway with the executor: it asks the model, runs the tool
calls of each answer in order, feeds their answers back wrapped under a fresh nonce, and ends the turn on a reply with
no tool call, on a limit or on a failure. A proposal waits for a person, and that wait does not count as active time."""

import asyncio
import re
import time
from dataclasses import replace

import pytest
from agents_helpers import ASK, make_profile, make_session, profile_now, turn_for
from approvals_helpers import approve, as_role, decide, make_allowlist_entry
from conftest import owner_session
from gateway_helpers import fake_server_in, gateway_with_executor, make_inventory
from model_stub import ModelStub
from sqlalchemy import select

from app.agents.driver import AgentSaid, AgentWriting, ToolAnswered, TurnEnded
from app.agents.litellm_driver import LiteLlmDriver
from app.agents.models import ToolCall
from app.approvals.models import Approval
from app.approvals.sweeper import sweep

LIST_SERVERS = {"tool_calls": [{"name": "list_servers", "arguments": {}}]}
ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}
USER = ((1, "user", {"text": "How are the servers?"}),)


@pytest.fixture
async def world(clean_auth, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    server = await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    async with ModelStub() as stub, gateway_with_executor(gateway_sessions, executor_sessions) as url:
        yield stub, url, inventory, server


def turn(world, model: str = "openai/megoo-stub", **profile):
    stub, url, inventory, _ = world
    return turn_for(inventory.admin_session, profile_now(stub.url, **profile), USER, url, model=model)


async def run(turn) -> list:
    """The turn's events without the pieces of the answers being written."""
    return [event for event in await run_all(turn) if not isinstance(event, AgentWriting)]


async def run_all(turn) -> list:
    return [event async for event in LiteLlmDriver().run_turn(turn)]


def proposing(command: str = "hostname") -> dict:
    return {"tool_calls": [{"name": "run_command", "arguments": {**ASKED, "servers": ["app-1"], "command": command}}]}


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list((await session.scalars(select(ToolCall).order_by(ToolCall.created_at))).all())


async def pending(timeout: float = 20) -> Approval:
    deadline = time.monotonic() + timeout
    while True:
        async with owner_session() as session:
            rows = list((await session.scalars(select(Approval).where(Approval.state == "pending"))).all())
        if rows or time.monotonic() > deadline:
            [row] = rows
            return row
        await asyncio.sleep(0.1)


async def test_a_read_tool_then_a_reply(world):
    stub, url, inventory, _ = world
    stub.script = [{"tool_calls": [{"name": "list_servers", "arguments": {}}]}, {"text": "All is well."}]

    events = await run(turn_for(inventory.admin_session, profile_now(stub.url), USER, url, key="sk-provider"))

    said, answered, replied = events
    assert isinstance(said, AgentSaid)
    [asked] = said.tool_calls
    assert (asked.name, asked.arguments) == ("list_servers", {})
    assert (said.input_tokens, said.output_tokens, said.cost_microusd) == (11, 7, None)
    assert isinstance(answered, ToolAnswered)
    [row] = await tool_calls()
    assert (answered.call_id, answered.tool, answered.is_error) == (asked.id, "list_servers", False)
    assert answered.tool_call_id == row.id
    assert re.fullmatch(r"[0-9a-f]{16}", answered.nonce)
    assert "servers" in answered.answer
    assert replied == AgentSaid("All is well.", (), 11, 7, None)
    first, second = stub.requests
    assert first["authorization"] == "Bearer sk-provider"
    names = sorted(tool["function"]["name"] for tool in first["body"]["tools"])
    assert "list_servers" in names and "run_command" in names
    [tool_message] = [m for m in second["body"]["messages"] if m["role"] == "tool"]
    assert tool_message["tool_call_id"] == asked.id
    assert tool_message["content"].startswith(f'<tool-data id="{answered.nonce}" tool="list_servers"')
    assert tool_message["content"].endswith(f'</tool-data id="{answered.nonce}">')
    assert [m["role"] for m in second["body"]["messages"]] == ["system", "user", "assistant", "tool"]


async def test_several_tool_calls_of_one_answer_run_in_order(world):
    stub = world[0]
    stub.script = [
        {"tool_calls": [{"name": "list_servers", "arguments": {}}, {"name": "list_secrets", "arguments": {}}]},
        {"text": "Done."},
    ]

    events = await run(turn(world))

    said, first, second, replied = events
    assert [call.name for call in said.tool_calls] == ["list_servers", "list_secrets"]
    assert [(first.tool, first.call_id), (second.tool, second.call_id)] == [
        ("list_servers", said.tool_calls[0].id),
        ("list_secrets", said.tool_calls[1].id),
    ]
    assert first.nonce != second.nonce
    rows = await tool_calls()
    assert [row.tool for row in rows] == ["list_servers", "list_secrets"]
    assert replied.text == "Done."


async def test_an_approved_proposal_answers_its_run_and_the_turn_goes_on(world):
    stub, _, inventory, _ = world
    stub.script = [proposing("hostname"), {"text": "It ran."}]

    async def approving():
        await approve((await pending()).id, inventory.owner)

    deciding = asyncio.create_task(approving())
    events = await run(turn(world))
    await deciding

    said, answered, replied = events
    assert said.tool_calls[0].name == "run_command"
    assert answered.is_error is False
    assert answered.answer["outcome"] == "run"
    [step] = answered.answer["steps"]
    assert step["results"][0]["exit_status"] == 0
    assert replied.text == "It ran."


async def test_a_rejected_proposal_answers_rejected_and_the_turn_goes_on(world):
    stub, _, inventory, _ = world
    stub.script = [proposing("echo no"), {"text": "Understood."}]

    async def rejecting():
        await decide((await pending()).id, "rejected", inventory.owner)

    deciding = asyncio.create_task(rejecting())
    events = await run(turn(world))
    await deciding

    _, answered, replied = events
    assert answered.is_error is True
    assert answered.answer == {"outcome": "rejected", "reason": "Not now", "by": "owner@example.com"}
    assert replied.text == "Understood."


async def test_an_expired_proposal_answers_expired_and_the_turn_goes_on(world):
    stub = world[0]
    stub.script = [proposing("echo late"), {"text": "Too late."}]

    async def expiring():
        row = await pending()
        await as_role("UPDATE approvals SET expires_at = now() - interval '1 second' WHERE id = :id", {"id": row.id})
        await sweep()

    deciding = asyncio.create_task(expiring())
    events = await run(turn(world))
    await deciding

    _, answered, replied = events
    assert answered.answer == {"outcome": "rejected", "reason": "expired", "by": None}
    assert replied.text == "Too late."


async def test_the_gateways_max_commands_refusal_ends_the_turn_after_its_row(world):
    stub, url, inventory, server = world
    await make_allowlist_entry(server.id, "uptime", inventory.owner)
    stub.script = [{"tool_calls": [proposing("uptime")["tool_calls"][0], proposing("uptime")["tool_calls"][0]]}]
    session_id = await make_session(inventory.admin, await make_profile(max_commands=1, api_base=stub.url), ASK)

    events = await run(turn_for(session_id, profile_now(stub.url, max_commands=1), USER, url))

    said, ran, refused, ended = events
    assert len(said.tool_calls) == 2
    assert ran.answer["outcome"] == "run"
    rows = await tool_calls()
    assert len(rows) == 2
    assert (refused.is_error, refused.answer, refused.tool_call_id) == (True, {"error": "max_commands"}, rows[1].id)
    assert (rows[1].state, rows[1].detail) == ("failed", "max_commands")
    assert ended == TurnEnded("limit_reached", "max_commands")


async def test_a_model_slower_than_the_timeout_reaches_the_limit(world):
    stub = world[0]
    stub.delay = 2

    events = await run(turn(world, timeout_seconds=1))

    assert events == [TurnEnded("limit_reached", "timeout")]


async def test_waiting_for_a_person_does_not_count_against_the_timeout(world):
    stub, _, inventory, _ = world
    stub.script = [proposing("hostname"), {"text": "It ran."}]

    async def approving_late():
        row = await pending()
        await asyncio.sleep(3)
        await approve(row.id, inventory.owner)

    deciding = asyncio.create_task(approving_late())
    events = await run(turn(world, timeout_seconds=2))
    await deciding

    _, answered, replied = events
    assert answered.answer["outcome"] == "run"
    assert replied == AgentSaid("It ran.", (), 11, 7, None)


async def test_the_fifty_first_model_call_reaches_the_limit(world):
    stub = world[0]
    stub.script = [{"tool_calls": [{"name": "list_servers", "arguments": {}}]} for _ in range(51)]

    events = await run(turn(world))

    assert len(stub.requests) == 50
    assert sum(isinstance(event, AgentSaid) for event in events) == 50
    assert events[-1] == TurnEnded("limit_reached", "model_calls")


async def test_a_turn_with_its_own_cap_stops_there(world):
    stub = world[0]
    stub.script = [LIST_SERVERS for _ in range(4)]

    events = await run(replace(turn(world), max_model_calls=2))

    assert len(stub.requests) == 2
    assert [type(event) for event in events] == [AgentSaid, ToolAnswered, AgentSaid, ToolAnswered, TurnEnded]
    assert events[-1] == TurnEnded("limit_reached", "model_calls")


async def test_the_token_budget_ends_the_turn_and_the_session(world):
    stub = world[0]
    stub.script = [{"tool_calls": [{"name": "list_servers", "arguments": {}}]}, proposing("hostname")]

    events = await run(turn(world, token_budget=20))

    said, answered, said_again, ended = events
    assert isinstance(answered, ToolAnswered)
    assert said_again.tool_calls[0].name == "run_command"
    assert ended == TurnEnded("limit_reached", "token_budget", end_session=True)
    assert [row.tool for row in await tool_calls()] == ["list_servers"]


async def test_a_session_past_its_token_budget_asks_nothing(world):
    stub, url, inventory, _ = world
    profile = profile_now(stub.url, token_budget=20)

    events = await run(turn_for(inventory.admin_session, profile, USER, url, tokens_used=20))

    assert events == [TurnEnded("limit_reached", "token_budget", end_session=True)]
    assert stub.requests == []


async def test_a_refused_key_fails_the_turn(world):
    stub = world[0]
    stub.status = 401

    events = await run(turn(world))

    assert events == [TurnEnded("turn_failed", "key_refused")]


async def test_a_wrong_session_token_fails_the_turn(world):
    stub, url, inventory, _ = world

    events = await run(
        turn_for(inventory.admin_session, profile_now(stub.url), USER, url, session_token="not-a-token")
    )

    assert events == [TurnEnded("turn_failed", "gateway_unavailable")]
    assert stub.requests == []


async def test_cancelling_the_turn_while_a_proposal_waits_withdraws_it(world):
    stub = world[0]
    stub.script = [proposing("echo gone")]

    running = asyncio.create_task(run(turn(world)))
    await pending()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    deadline = time.monotonic() + 10
    while (row := (await tool_calls())[0]).state == "pending" and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    assert (row.state, row.detail) == ("failed", "caller_gone")


async def test_a_priced_model_gives_the_cost(world):
    stub = world[0]
    stub.script = [{"text": "Hello."}]

    [said] = await run(turn(world, model="openai/gpt-4o-mini"))

    assert said.text == "Hello."
    assert isinstance(said.cost_microusd, int) and said.cost_microusd > 0


async def test_arguments_that_are_not_json_answer_invalid_arguments_without_the_gateway(world):
    stub = world[0]
    stub.script = [{"tool_calls": [{"name": "list_servers", "arguments": "{not json"}]}, {"text": "Sorry."}]

    events = await run(turn(world))

    said, answered, replied = events
    assert said.tool_calls[0].arguments is None
    assert answered.call_id == said.tool_calls[0].id
    assert (answered.tool, answered.is_error, answered.answer) == ("list_servers", True, {"error": "invalid_arguments"})
    assert answered.tool_call_id is None
    assert await tool_calls() == []
    assert replied.text == "Sorry."


async def test_a_text_reply_is_written_in_pieces_before_it_is_said(world):
    stub = world[0]
    stub.script = [{"text": "The disk is fine."}]

    events = await run_all(turn(world))

    *pieces, said = events
    assert len(pieces) > 1
    assert all(isinstance(piece, AgentWriting) for piece in pieces)
    assert "".join(piece.text for piece in pieces) == said.text == "The disk is fine."


async def test_a_tool_call_answer_is_not_written_in_pieces(world):
    stub = world[0]
    stub.script = [LIST_SERVERS, {"text": "Done.", "pieces": ["Done."]}]

    events = await run_all(turn(world))

    assert [type(event) for event in events] == [AgentSaid, ToolAnswered, AgentWriting, AgentSaid]


async def test_a_stream_that_fails_midway_ends_the_turn_after_its_first_piece(world):
    stub = world[0]
    stub.script = [{"text": "The disk is fine.", "fail_after": 1}]

    events = await run_all(turn(world))

    piece, ended = events
    assert piece == AgentWriting("The ")
    assert isinstance(ended, TurnEnded) and ended.event == "turn_failed"


async def test_cancelling_the_turn_while_it_is_written_cancels_the_model_call(world):
    # A stop cancels the task that runs the turn.
    stub = world[0]
    stub.script = [{"text": "The disk is fine.", "piece_delay": 2}]  # the call would take 8 s
    before = asyncio.all_tasks()
    events: list = []
    first = asyncio.Event()

    async def running():
        async for event in LiteLlmDriver().run_turn(turn(world)):
            events.append(event)
            first.set()

    task = asyncio.create_task(running())
    await asyncio.wait_for(first.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert events == [AgentWriting("The ")]
    deadline = time.monotonic() + 1
    while (left := [t for t in asyncio.all_tasks() - before if not _the_stubs(t)]) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert left == []


def _the_stubs(task: asyncio.Task) -> bool:
    """The stub's own handler, which sleeps before its next piece whatever the caller does."""
    return "ModelStub" in task.get_coro().__qualname__
