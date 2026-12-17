"""The ACP driver's turn, against the model stub, the relay, the real gateway with the executor, and an ACP agent in a
loopback sandbox: the test agent of tools/sandbox/test-agent, or a scripted one. A turn opens one sandbox, gives the
agent the replay and the instructions, and yields the agent's message and tool calls as the rows of a LiteLLM turn: each
tool row linked to the gateway's record of its call, each agent row with the growth of the relay's usage count, and the
turn's two tokens removed."""

from typing import Any
from unittest.mock import ANY

import pytest
from acp_helpers import ScriptedAgent, acp_turn, acp_world, make_acp_profile, sandboxes
from agents_helpers import ASK, LIST_SERVERS, make_session, tool_calls, transcript_of
from conftest import owner_session
from gateway_helpers import TEST_KEY, fake_server_in
from relay_helpers import KEY

from app.agents import replay
from app.agents.driver import (
    AgentSaid,
    AgentWriting,
    SandboxEnded,
    SandboxStarted,
    ToolAnswered,
    ToolCallAsked,
    TurnEnded,
    TurnEvent,
)
from app.agents.models import AgentMessage, AgentSessionUsage
from app.gateway import tokens as gateway_tokens
from app.relay import tokens as relay_tokens


@pytest.fixture
async def world(
    clean_auth, worker_sessions, gateway_sessions, relay_sessions, executor_sessions, executor, fake_server
):
    async with acp_world(gateway_sessions, executor_sessions, relay_sessions, worker_sessions) as w:
        await fake_server_in(fake_server, w.inventory.staging.server_group_id, "app-1")
        yield w


async def _owed(world, *rows: tuple[str, dict], **profile: Any):
    """An admin's session on a new ACP profile at the stub, owed its turn: `rows`, then the person's message. Gives the
    session's and the profile's IDs."""
    profile_id = await make_acp_profile(api_base=world.stub.url, **profile)
    session_id = await make_session(world.inventory.admin, profile_id, *rows, ASK, backend="acp")
    return session_id, profile_id


async def _run(driver, session_id, profile_id) -> list[TurnEvent]:
    transcript = [(row.seq, row.role, row.content) for row in await transcript_of(session_id)]
    turn = await acp_turn(session_id, profile_id, transcript)
    return [event async for event in driver.run_turn(turn)]


def _rows(events: list[TurnEvent]) -> list[TurnEvent]:
    return [event for event in events if not isinstance(event, AgentWriting)]


async def test_a_turn_tours_the_gateway_and_writes_linked_rows(world):
    world.stub.script = [LIST_SERVERS, {"text": "All is well."}]
    session_id, profile_id = await _owed(world)
    agents = world.test_agents()

    events = await _run(world.driver(sandboxes=agents), session_id, profile_id)

    [call] = await tool_calls()
    started, said, answered, replied, ended = _rows(events)
    assert started == SandboxStarted("test")
    assert said.text is None
    [asked] = said.tool_calls
    assert (asked.name, asked.arguments) == ("list_servers", {})
    assert isinstance(answered, ToolAnswered)
    assert (answered.call_id, answered.tool, answered.is_error) == (asked.id, "list_servers", False)
    assert answered.tool_call_id == call.id
    assert "app-1" in [server["name"] for server in answered.answer["servers"]]
    assert (replied.text, replied.tool_calls) == ("All is well.", ())
    assert ended == SandboxEnded("test", ANY, "closed")
    assert agents.opened == [("test", session_id)]


async def test_the_profiles_model_reaches_the_sandbox(world):
    world.stub.script = [{"text": "All is well."}]
    session_id, profile_id = await _owed(world, model="openai/megoo-stub")
    agents = world.test_agents()

    await _run(world.driver(sandboxes=agents), session_id, profile_id)

    assert agents.models == ["openai/megoo-stub"]


async def test_a_profile_without_a_model_fails_no_model_and_opens_nothing(world):
    session_id, profile_id = await _owed(world, model=None)
    agents = world.test_agents()

    events = await _run(world.driver(sandboxes=agents), session_id, profile_id)

    assert events == [TurnEnded("turn_failed", "no_model")]
    assert agents.opened == []

async def test_tokens_on_the_rows_come_from_the_usage_count(world):
    world.stub.script = [LIST_SERVERS, {"text": "All is well."}]
    session_id, profile_id = await _owed(world)

    events = await _run(world.driver(), session_id, profile_id)

    said, replied = [event for event in events if isinstance(event, AgentSaid)]
    assert (said.input_tokens, said.output_tokens, said.cost_microusd) == (11, 7, None)
    assert (replied.input_tokens, replied.output_tokens, replied.cost_microusd) == (11, 7, None)


async def test_only_the_growth_of_the_usage_count_is_given(world):
    world.stub.script = [{"text": "All is well."}]
    session_id, profile_id = await _owed(world, ASK, ("assistant", {"text": "Hello.", "tool_calls": []}))
    async with owner_session() as session:
        await session.execute(
            AgentMessage.__table__.update()
            .where(AgentMessage.session_id == session_id, AgentMessage.role == "assistant")
            .values(input_tokens=100, output_tokens=40)
        )
        session.add(AgentSessionUsage(session_id=session_id, input_tokens=100, output_tokens=40))
        await session.commit()

    events = await _run(world.driver(), session_id, profile_id)

    [replied] = [event for event in events if isinstance(event, AgentSaid)]
    assert (replied.text, replied.input_tokens, replied.output_tokens) == ("All is well.", 11, 7)


async def test_the_fallback_link_takes_the_oldest_row_of_the_tool(world):
    session_id, profile_id = await _owed(world)
    agent = ScriptedAgent(
        [
            ("gateway", "list_servers", {}),
            ("tool", "c1", "list_servers", {"x": 1}),
            ("done", "c1", {"servers": []}, False),
            ("say", "Done."),
        ]
    )

    events = await _run(world.driver(sandboxes=sandboxes(lambda _: agent)), session_id, profile_id)

    [call] = await tool_calls()
    assert call.arguments == {}
    [answered] = [event for event in events if isinstance(event, ToolAnswered)]
    assert answered.tool_call_id == call.id


async def test_a_built_in_tool_call_is_never_linked(world):
    session_id, profile_id = await _owed(world)
    agent = ScriptedAgent([("tool", "c1", "Bash", {"command": "ls"}), ("done", "c1", "README.md", False)])

    events = await _run(world.driver(sandboxes=sandboxes(lambda _: agent)), session_id, profile_id)

    said, answered, replied = [event for event in events if isinstance(event, AgentSaid | ToolAnswered)]
    assert said.tool_calls == (ToolCallAsked("c1", "Bash", {"command": "ls"}),)
    assert (answered.tool, answered.answer, answered.tool_call_id) == ("Bash", "README.md", None)
    assert replied.tool_calls == ()


async def test_hermes_is_started_without_the_http_mcp_line(world):
    session_id, profile_id = await _owed(world, agent="hermes")
    agent = ScriptedAgent([("say", "Hello.")], http_mcp=False)

    events = await _run(world.driver(sandboxes=sandboxes(lambda _: agent)), session_id, profile_id)

    [replied] = [event for event in events if isinstance(event, AgentSaid)]
    assert replied.text == "Hello."
    assert not [event for event in events if isinstance(event, TurnEnded)]


async def test_hermes_gets_its_own_start_time_over_the_drivers(world):
    session_id, profile_id = await _owed(world, agent="hermes")
    agent = ScriptedAgent([("say", "Hello.")], http_mcp=False, start_delay=1)

    events = await _run(world.driver(sandboxes=sandboxes(lambda _: agent), start_timeout=0.2), session_id, profile_id)

    [replied] = [event for event in events if isinstance(event, AgentSaid)]
    assert replied.text == "Hello."
    assert not [event for event in events if isinstance(event, TurnEnded)]


async def test_the_replay_and_instructions_reach_the_agent(world):
    earlier = [ASK, ("assistant", {"text": "All is well.", "tool_calls": []})]
    session_id, profile_id = await _owed(world, *earlier, system_instructions="Be brief.")
    agent = ScriptedAgent([("say", "Still well.")])

    await _run(world.driver(sandboxes=sandboxes(lambda _: agent)), session_id, profile_id)

    transcript = [(row.seq, row.role, row.content) for row in await transcript_of(session_id)]
    [block] = agent.system_prompt.content
    assert block.text == replay.instructions("Be brief.")
    assert agent.prompts == [replay.first_prompt(transcript)]


async def test_without_the_system_prompt_capability_the_instructions_lead_the_prompt(world):
    session_id, profile_id = await _owed(world, system_instructions="Be brief.")
    agent = ScriptedAgent([("say", "Hello.")], system_prompt=False)

    await _run(world.driver(sandboxes=sandboxes(lambda _: agent)), session_id, profile_id)

    transcript = [(row.seq, row.role, row.content) for row in await transcript_of(session_id)]
    assert agent.system_prompt is None
    assert agent.prompts == [replay.instructions("Be brief.") + "\n\n" + replay.first_prompt(transcript)]


async def test_the_turns_tokens_are_removed_from_rows(world):
    session_id, profile_id = await _owed(world)
    session_token = gateway_tokens.make(TEST_KEY, session_id)
    relay_token = relay_tokens.make(KEY, session_id)
    agent = ScriptedAgent([("say", f"Mine are {session_token} and {relay_token}.")])

    events = await _run(world.driver(sandboxes=sandboxes(lambda _: agent)), session_id, profile_id)

    [replied] = [event for event in events if isinstance(event, AgentSaid)]
    assert replied.text == "Mine are [removed] and [removed]."
    shown = "".join(event.text for event in events if isinstance(event, AgentWriting))
    assert session_token not in shown and relay_token not in shown
