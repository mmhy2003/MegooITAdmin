"""The worker's runner on an ACP session, in the world of test_acp_driver.py, with a vault door that refuses every
opening: an ACP turn never opens the provider key (the relay does). Each turn's rows are written with their audit
events, and its sandbox's start and end are audited without a row; when a stop cuts the driver short, the runner
writes the sandbox's end itself."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from acp_helpers import LoopbackSandbox, ScriptedAgent, acp_world, make_acp_profile, refusing, sandboxes
from agents_helpers import ASK, LIST_SERVERS, make_session, notes_of, roles_of
from auth_helpers import events
from gateway_helpers import TEST_KEY, fake_server_in
from vault_door_helpers import refusing_door

from app.agents import actions
from app.agents.worker.runner import Runner
from app.core.config import get_settings


class closing(sandboxes):
    """sandboxes() that also records each sandbox once it is closed."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.closed: list[LoopbackSandbox] = []

    @asynccontextmanager
    async def __call__(self, settings: Any, agent: str, session_id: Any, model: str) -> AsyncIterator[LoopbackSandbox]:
        opened = None
        try:
            async with super().__call__(settings, agent, session_id, model) as sandbox:
                opened = sandbox
                yield sandbox
        finally:
            if opened is not None:
                self.closed.append(opened)


@pytest.fixture
async def world(
    clean_auth, worker_sessions, gateway_sessions, relay_sessions, executor_sessions, executor, fake_server
):
    async with acp_world(gateway_sessions, executor_sessions, relay_sessions, worker_sessions) as w:
        await fake_server_in(fake_server, w.inventory.staging.server_group_id, "app-1")
        w.settings = get_settings().model_copy(update={"gateway_url": w.gateway_url, "gateway_session_key": TEST_KEY})
        yield w


def _runner(world, driver) -> Runner:
    return Runner(world.worker_sessions, world.settings, vault=refusing_door, drivers=lambda backend: driver)


async def _owed(world) -> Any:
    profile_id = await make_acp_profile(api_base=world.stub.url)
    return await make_session(world.inventory.admin, profile_id, ASK, backend="acp")


async def test_an_acp_turn_is_written_with_its_events(world):
    world.stub.script = [LIST_SERVERS, {"text": "All is well."}]
    session_id = await _owed(world)

    await _runner(world, world.driver()).run_turn(session_id)

    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "assistant", "tool", "assistant"]
    assert roles[-1][1] == {"text": "All is well.", "tool_calls": []}
    sent = await events(actions.AGENT_MESSAGE_SENT)
    assert [(e.result_detail["input_tokens"], e.result_detail["output_tokens"]) for e in sent] == [(11, 7), (11, 7)]
    [started] = await events(actions.AGENT_SESSION_SANDBOX_STARTED)
    [ended] = await events(actions.AGENT_SESSION_SANDBOX_ENDED)
    assert started.result_detail == {"agent": "test"}
    assert (ended.result_detail["agent"], ended.result_detail["reason"]) == ("test", "closed")
    assert await events(actions.AGENT_SESSION_TURN_ENDED) == []


async def test_the_provider_key_is_not_opened_for_an_acp_turn(world):
    world.stub.script = [{"text": "Hello."}]
    session_id = await _owed(world)

    await _runner(world, world.driver()).run_turn(session_id)

    # The door refuses every opening: had the runner asked it, the turn would end with vault_unavailable.
    assert await notes_of(session_id) == []
    assert (await roles_of(session_id))[-1] == ("assistant", {"text": "Hello.", "tool_calls": []})
    assert [request["authorization"] for request in world.stub.requests] == ["Bearer sk-provider"]


async def test_an_acp_turn_is_given_nothing(world):
    world.stub.script = [{"text": "Hello."}]
    session_id = await _owed(world)
    asked = []

    async def recall(*args):
        asked.append(args)
        return [{"entry_id": "one", "version": 1, "text": "Restart nginx."}]

    driver = world.driver()
    runner = Runner(
        world.worker_sessions, world.settings, vault=refusing_door, drivers=lambda backend: driver, recall=recall
    )
    await runner.run_turn(session_id)

    assert asked == []
    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]


async def test_a_stop_ends_the_turn_and_the_runner_writes_the_sandbox_end(world):
    session_id = await _owed(world)
    agent = ScriptedAgent([("say", "Working."), ("sleep", 60)])
    opened = closing(lambda _: agent)
    runner = _runner(world, world.driver(sandboxes=opened))

    await runner.offer(session_id)
    deadline = time.monotonic() + 10
    while not agent.prompts and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert agent.prompts
    await runner.stop(session_id)

    assert (await notes_of(session_id))[-1] == {"event": "turn_stopped", "reason": None}
    [ended] = await events(actions.AGENT_SESSION_SANDBOX_ENDED)
    assert ended.result_detail == {"agent": "test", "exit_code": None, "reason": "stopped"}
    assert len(opened.closed) == 1
    assert session_id not in runner.running


async def test_a_launcher_refusal_is_a_note(world):
    session_id = await _owed(world)

    await _runner(world, world.driver(sandboxes=refusing("too_many_sandboxes"))).run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "turn_failed", "reason": "too_many_sandboxes"}]
    assert await events(actions.AGENT_SESSION_SANDBOX_STARTED) == []
    assert await events(actions.AGENT_SESSION_SANDBOX_ENDED) == []


async def test_a_session_without_a_driver_still_fails_backend_unavailable(world):
    session_id = await _owed(world)

    await _runner(world, None).run_turn(session_id)

    assert await notes_of(session_id) == [{"event": "turn_failed", "reason": "backend_unavailable"}]
