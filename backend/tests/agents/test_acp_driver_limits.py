"""The ACP driver's limits and failures, in the world of test_acp_driver.py. The limits come from the platform's own
records: the token budget from the relay's usage count, the command limit from the gateway's tool calls, the timeout
from the worker's clock, stopped while a proposal waits for a person. A limit or a failure closes the sandbox and ends
the turn with its note; rows already yielded stay, and a group of calls without results is yielded before the note."""

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
from acp_helpers import ScriptedAgent, acp_turn, acp_world, make_acp_profile, refusing, sandboxes
from agents_helpers import ASK, LIST_SERVERS, make_session, pending, proposing, tool_calls, transcript_of
from approvals_helpers import approve, make_allowlist_entry
from conftest import owner_session
from gateway_helpers import fake_server_in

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
from app.agents.models import AgentSessionUsage


@pytest.fixture
async def world(
    clean_auth, worker_sessions, gateway_sessions, relay_sessions, executor_sessions, executor, fake_server
):
    async with acp_world(gateway_sessions, executor_sessions, relay_sessions, worker_sessions) as w:
        w.server = await fake_server_in(fake_server, w.inventory.staging.server_group_id, "app-1")
        yield w


async def _owed(world, **profile: Any):
    profile_id = await make_acp_profile(api_base=world.stub.url, **profile)
    session_id = await make_session(world.inventory.admin, profile_id, ASK, backend="acp")
    return session_id, profile_id


async def _turn(session_id, profile_id):
    transcript = [(row.seq, row.role, row.content) for row in await transcript_of(session_id)]
    return await acp_turn(session_id, profile_id, transcript)


async def _run(driver, session_id, profile_id, max_model_calls: int | None = None) -> list[TurnEvent]:
    turn = replace(await _turn(session_id, profile_id), max_model_calls=max_model_calls)
    return [event async for event in driver.run_turn(turn)]


def _rows(events: list[TurnEvent]) -> list[TurnEvent]:
    return [event for event in events if not isinstance(event, AgentWriting)]


def _scripted(agent: ScriptedAgent) -> sandboxes:
    return sandboxes(lambda _: agent)


async def test_a_used_up_budget_ends_the_turn_before_any_sandbox(world):
    session_id, profile_id = await _owed(world, token_budget=100)
    async with owner_session() as session:
        session.add(AgentSessionUsage(session_id=session_id, input_tokens=60, output_tokens=40))
        await session.commit()
    agents = world.test_agents()

    events = await _run(world.driver(sandboxes=agents), session_id, profile_id)

    assert events == [TurnEnded("limit_reached", "token_budget", end_session=True)]
    assert agents.opened == []


async def test_the_relays_refusal_ends_the_turn_and_the_session_at_the_budget(world):
    world.stub.script = [LIST_SERVERS, {"text": "All is well."}]
    session_id, profile_id = await _owed(world, token_budget=10)

    events = await _run(world.driver(), session_id, profile_id)

    assert events[-2:] == [
        SandboxEnded("test", events[-2].exit_code, "token_budget"),
        TurnEnded("limit_reached", "token_budget", end_session=True),
    ]
    assert len(world.stub.requests) <= 2
    assert not any(isinstance(event, AgentSaid) and event.text == "All is well." for event in events)


async def test_a_reply_past_the_budget_is_kept_and_then_ends_the_session(world):
    world.stub.script = [{"text": "All is well."}]
    session_id, profile_id = await _owed(world, token_budget=10)

    events = await _run(world.driver(), session_id, profile_id)

    replied, ended, note = _rows(events)[1:]
    assert (replied.text, replied.tool_calls) == ("All is well.", ())
    assert (replied.input_tokens, replied.output_tokens) == (11, 7)
    assert ended == SandboxEnded("test", ended.exit_code, "token_budget")
    assert note == TurnEnded("limit_reached", "token_budget", end_session=True)


class _Spending(ScriptedAgent):
    """A scripted agent that also plays ("spend", n): the relay's usage count of its session grows by n tokens."""

    def __init__(self, session_id, script: list[tuple]) -> None:
        super().__init__(script)
        self.session_id = session_id

    async def _play(self, session_id: str, kind: str, *args) -> None:
        if kind != "spend":
            return await super()._play(session_id, kind, *args)
        async with owner_session() as session:
            session.add(AgentSessionUsage(session_id=self.session_id, input_tokens=args[0], output_tokens=0))
            await session.commit()


async def test_a_reached_limit_wins_over_the_agents_failure(world):
    session_id, profile_id = await _owed(world, token_budget=10)
    agent = _Spending(session_id, [("spend", 100), ("exit",)])

    events = await _run(world.driver(sandboxes=_scripted(agent), watch_seconds=5.0), session_id, profile_id)

    assert _rows(events)[-2:] == [
        SandboxEnded("test", events[-2].exit_code, "token_budget"),
        TurnEnded("limit_reached", "token_budget", end_session=True),
    ]


async def test_a_reply_still_coming_past_the_budget_is_kept_through_the_watch(world):
    # The relay counts the answer before its last bytes, so a watch can see the budget reached while the agent still
    # writes the reply that answer brought.
    session_id, profile_id = await _owed(world, token_budget=10)
    agent = _Spending(session_id, [("say", "All is "), ("spend", 100), ("sleep", 0.5), ("say", "well.")])

    events = await _run(world.driver(sandboxes=_scripted(agent), watch_seconds=0.05), session_id, profile_id)

    replied, ended, note = _rows(events)[1:]
    assert (replied.text, replied.tool_calls) == ("All is well.", ())
    assert ended == SandboxEnded("test", ended.exit_code, "token_budget")
    assert note == TurnEnded("limit_reached", "token_budget", end_session=True)


async def test_the_gateways_command_limit_ends_the_turn(world):
    await make_allowlist_entry(world.server.id, "uptime", world.inventory.owner)
    uptime = proposing("uptime")["tool_calls"][0]
    world.stub.script = [{"tool_calls": [uptime, uptime]}, {"text": "Ran it twice."}]
    session_id, profile_id = await _owed(world, max_commands=1)

    events = await _run(world.driver(watch_seconds=1.0), session_id, profile_id)

    ran, refused = [event for event in events if isinstance(event, ToolAnswered)]
    assert ran.answer["outcome"] == "run"
    rows = await tool_calls()
    assert (refused.is_error, refused.answer, refused.tool_call_id) == (True, {"error": "max_commands"}, rows[1].id)
    assert events[-2:] == [
        SandboxEnded("test", events[-2].exit_code, "max_commands"),
        TurnEnded("limit_reached", "max_commands"),
    ]


async def test_the_timeout_ends_the_turn_and_closes_the_sandbox(world):
    session_id, profile_id = await _owed(world, timeout_seconds=1)
    agent = ScriptedAgent([("sleep", 5), ("say", "Late.")])

    began = time.monotonic()
    events = await _run(world.driver(sandboxes=_scripted(agent)), session_id, profile_id)

    assert time.monotonic() - began < 3
    assert _rows(events) == [
        SandboxStarted("test"),
        SandboxEnded("test", events[-2].exit_code, "timeout"),
        TurnEnded("limit_reached", "timeout"),
    ]


async def test_a_pending_proposal_stops_the_clock(world):
    world.stub.script = [proposing("hostname"), {"text": "It ran."}]
    # The wait is longer than the limit; the limit leaves room for a loaded host, where the rest takes over 2 s.
    session_id, profile_id = await _owed(world, timeout_seconds=5)

    async def approving_late():
        row = await pending()
        await asyncio.sleep(7)
        await approve(row.id, world.inventory.owner)

    deciding = asyncio.create_task(approving_late())
    events = await _run(world.driver(), session_id, profile_id)
    await deciding

    said, answered, replied, ended = _rows(events)[1:]
    assert answered.answer["outcome"] == "run"
    assert (replied.text, replied.tool_calls) == ("It ran.", ())
    assert ended == SandboxEnded("test", ended.exit_code, "closed")


async def test_max_turn_requests_is_the_model_calls_limit(world):
    session_id, profile_id = await _owed(world)
    agent = ScriptedAgent([("tool", "c1", "Bash", {"command": "ls"})], stop_reason="max_turn_requests")

    events = await _run(world.driver(sandboxes=_scripted(agent)), session_id, profile_id)

    _, said, ended, note = _rows(events)
    assert said.tool_calls == (ToolCallAsked("c1", "Bash", {"command": "ls"}),)
    assert ended == SandboxEnded("test", ended.exit_code, "model_calls")
    assert note == TurnEnded("limit_reached", "model_calls")


async def test_an_acp_turn_with_its_own_cap_stops_once_the_calls_are_answered(world):
    session_id, profile_id = await _owed(world)
    agent = ScriptedAgent(
        [
            ("tool", "c1", "Bash", {"command": "ls"}),
            ("done", "c1", "README.md", False),
            ("tool", "c2", "Bash", {"command": "pwd"}),
            ("tool", "c3", "Bash", {"command": "id"}),
            ("done", "c2", "/home/agent", False),
            ("sleep", 0.3),  # longer than a watch: the cap waits for c3 there too
            ("done", "c3", "agent", False),
            ("sleep", 5),
            ("say", "One call too many."),
        ]
    )

    events = await _run(
        world.driver(sandboxes=_scripted(agent), watch_seconds=0.1), session_id, profile_id, max_model_calls=2
    )

    _, first, _, second, *answered, ended, note = _rows(events)
    assert [call.id for call in first.tool_calls] == ["c1"]
    assert [call.id for call in second.tool_calls] == ["c2", "c3"]
    assert [(event.call_id, event.answer) for event in answered] == [("c2", "/home/agent"), ("c3", "agent")]
    assert ended == SandboxEnded("test", ended.exit_code, "model_calls")
    assert note == TurnEnded("limit_reached", "model_calls")


async def test_an_acp_turn_that_replies_at_its_cap_ends_without_a_note(world):
    session_id, profile_id = await _owed(world)
    agent = ScriptedAgent(
        [("tool", "c1", "Bash", {"command": "ls"}), ("done", "c1", "README.md", False), ("say", "One file.")]
    )

    events = await _run(world.driver(sandboxes=_scripted(agent)), session_id, profile_id, max_model_calls=2)

    *_, replied, ended = _rows(events)
    assert (replied.text, replied.tool_calls) == ("One file.", ())
    assert ended == SandboxEnded("test", ended.exit_code, "closed")


@pytest.mark.parametrize(
    ("stop_reason", "reason"),
    [("max_tokens", "agent_max_tokens"), ("refusal", "agent_refused"), ("cancelled", "agent_cancelled")],
)
async def test_each_other_stop_reason_fails_the_turn(world, stop_reason, reason):
    session_id, profile_id = await _owed(world)
    agent = ScriptedAgent([("say", "Half a")], stop_reason=stop_reason)

    events = await _run(world.driver(sandboxes=_scripted(agent)), session_id, profile_id)

    assert _rows(events) == [
        SandboxStarted("test"),
        SandboxEnded("test", events[-2].exit_code, reason),
        TurnEnded("turn_failed", reason),
    ]


@pytest.mark.parametrize("reason", ["sandboxes_off", "launcher_unavailable", "launcher_refused", "too_many_sandboxes"])
async def test_each_launcher_refusal_fails_the_turn_with_its_reason(world, reason):
    session_id, profile_id = await _owed(world)

    events = await _run(world.driver(sandboxes=refusing(reason)), session_id, profile_id)

    assert events == [TurnEnded("turn_failed", reason)]


@pytest.mark.parametrize(
    ("agent", "driver_options", "reason"),
    [
        (
            ScriptedAgent(
                [
                    ("tool", "c1", "Bash", {"command": "ls"}),
                    ("done", "c1", "README.md", False),
                    ("tool", "c2", "Bash", {"command": "pwd"}),
                    ("exit",),
                ]
            ),
            {},
            "agent_exited",
        ),
        (ScriptedAgent([("say", "Hello."), ("huge", 5 * 1024 * 1024)]), {}, "agent_protocol"),
        (ScriptedAgent(start_delay=1), {"start_timeout": 0.2}, "agent_too_slow"),
        (ScriptedAgent(http_mcp=False), {}, "agent_no_http_mcp"),
    ],
    ids=["exited", "protocol", "too_slow", "no_http_mcp"],
)
async def test_agent_failures(world, agent, driver_options, reason):
    session_id, profile_id = await _owed(world)

    events = await _run(world.driver(sandboxes=_scripted(agent), **driver_options), session_id, profile_id)

    *rows, ended, note = _rows(events)
    assert rows[0] == SandboxStarted("test")
    assert ended == SandboxEnded("test", ended.exit_code, reason)
    assert note == TurnEnded("turn_failed", reason)
    if reason == "agent_exited":
        said, answered, abandoned = rows[1:]
        assert said.tool_calls == (ToolCallAsked("c1", "Bash", {"command": "ls"}),)
        assert answered.answer == "README.md"
        assert (abandoned.text, abandoned.tool_calls) == (None, (ToolCallAsked("c2", "Bash", {"command": "pwd"}),))
    else:
        assert rows[1:] == []


class _Watched(sandboxes):
    """The test agent's sandboxes, with each one noted in `closed` once it has closed."""

    def __init__(self, agents: sandboxes) -> None:
        super().__init__(agents.agent_factory)
        self.closed: list[Any] = []

    @asynccontextmanager
    async def __call__(self, settings: Any, agent: str, session_id: Any, model: str):
        async with super().__call__(settings, agent, session_id, model) as sandbox:
            try:
                yield sandbox
            finally:
                self.closed.append(sandbox)


async def test_a_cancelled_turn_closes_the_sandbox(world):
    world.stub.script = [proposing("hostname"), {"text": "It ran."}]
    session_id, profile_id = await _owed(world)
    agents = _Watched(world.test_agents())
    turn = await _turn(session_id, profile_id)

    async def consume():
        return [event async for event in world.driver(sandboxes=agents).run_turn(turn)]

    consuming = asyncio.create_task(consume())
    await pending()
    consuming.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consuming

    assert len(agents.closed) == 1
    deadline = time.monotonic() + 10
    while True:
        [row] = await tool_calls()
        if row.state != "pending" or time.monotonic() > deadline:
            break
        await asyncio.sleep(0.1)
    assert (row.state, row.detail) == ("failed", "caller_gone")
