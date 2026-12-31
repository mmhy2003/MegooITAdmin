"""The worker's process, as the worker's role, against the model stub, the real gateway with the executor and the vault
door seen with the worker's token: its pop loop answers a pushed session, its scan answers owed turns whose push was
lost and turns a restart interrupted, both stop a running turn that a person asked to stop, its sweep ends idle
sessions, two workers never answer one turn twice, and its healthcheck reads the heartbeat. The process also runs the
write-ups, and ends them when it stops."""

import asyncio
import inspect
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from agents_helpers import (
    add_row,
    ended_at,
    make_profile,
    make_session,
    notes_of,
    owed,
    pending,
    proposing,
    roles_of,
)
from approvals_helpers import as_role, end_tool_call, make_tool_call
from auth_helpers import events
from gateway_helpers import TEST_KEY, fake_server_in, gateway_with_executor, make_inventory
from model_stub import ModelStub
from vault_door_helpers import AGENT_TOKEN, caller_door, vault_app

from app.agents import actions, queue, sessions_service
from app.agents.worker import health, tasks
from app.agents.worker.__main__ import serve
from app.agents.worker.runner import Runner
from app.agents.write_up_request import REQUEST
from app.core.config import get_settings
from app.core.valkey import valkey_client
from app.vault.door import use_door

BACKEND = Path(__file__).resolve().parents[2]
STOPPED = {"event": "turn_stopped", "reason": None}


@pytest.fixture
async def valkey():
    client = valkey_client()
    await client.delete(queue.QUEUE)
    yield client
    await client.delete(queue.QUEUE)
    await client.aclose()


@pytest.fixture
async def world(clean_auth, worker_sessions, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    use_door(caller_door(vault_app(executor_sessions), AGENT_TOKEN))
    runners: list[Runner] = []
    try:
        async with ModelStub() as stub, gateway_with_executor(gateway_sessions, executor_sessions) as url:
            settings = get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})

            def runner(**over) -> Runner:
                runners.append(Runner(worker_sessions, settings.model_copy(update=over)))
                return runners[-1]

            yield stub, inventory, runner
            for each in runners:
                await each.close()
    finally:
        use_door(None)


@asynccontextmanager
async def looping(*loops: Awaitable[None]):
    """Runs the loops while the block runs, then cancels them."""
    running = [asyncio.create_task(loop) for loop in loops]
    try:
        yield
        for task in running:
            assert not task.done(), "a loop ended by itself"
    finally:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def until(check: Callable[[], bool | Awaitable[bool]], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not await answer_of(check()):
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.1)


async def answer_of(check: bool | Awaitable[bool]) -> bool:
    return await check if inspect.isawaitable(check) else check


def replied(session_id, text: str = "Hello."):
    async def check() -> bool:
        return (await roles_of(session_id))[-1] == ("assistant", {"text": text, "tool_calls": []})

    return check


def noted(session_id, note: dict):
    async def check() -> bool:
        return note in await notes_of(session_id)

    return check


async def idle_for(session_id, hours: int) -> None:
    """Moves the session's start and every row of its transcript `hours` back."""
    params = {"id": session_id, "hours": hours}
    ago = "now() - make_interval(hours => :hours)"
    await as_role(f"UPDATE agent_sessions SET started_at = {ago} WHERE id = :id", params)
    await as_role(f"UPDATE agent_messages SET created_at = {ago} WHERE session_id = :id", params)


async def test_a_pushed_session_is_answered_from_the_queue(world, valkey):
    stub, _, runner = world
    stub.script = [{"text": "Hello."}]
    runner = runner()
    session_id = await owed(world)

    async with looping(tasks.pop_loop(runner, valkey)):
        assert await queue.push(session_id) is True
        await until(replied(session_id), timeout=5)

    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]


async def test_the_scan_answers_an_owed_session_with_no_push(world, worker_sessions):
    stub, _, runner = world
    stub.script = [{"text": "Hello."}]
    session_id = await owed(world)

    async with looping(tasks.scan_loop(runner(), worker_sessions, every=3600)):
        await until(replied(session_id), timeout=5)


async def test_the_scan_leaves_a_running_turn_alone(world, worker_sessions):
    stub, _, runner = world
    stub.script = [proposing("echo x")]
    runner = runner()
    session_id = await owed(world)
    await runner.offer(session_id)
    await pending()
    task = runner.running[session_id]

    async with looping(tasks.scan_loop(runner, worker_sessions, every=0.2)):
        await asyncio.sleep(1)

    assert runner.running[session_id] is task and not task.done()
    assert len(stub.requests) == 1
    assert await notes_of(session_id) == []


async def test_a_stop_pushed_while_a_proposal_waits_stops_the_turn(world, valkey):
    stub, inventory, runner = world
    stub.script = [proposing("echo x")]
    runner = runner()
    session_id = await owed(world)

    async with looping(tasks.pop_loop(runner, valkey)):
        await queue.push(session_id)
        await pending()
        await add_row(session_id, "system", {"event": "stop_requested", "by": str(inventory.admin)})
        await queue.push(session_id)
        await until(noted(session_id, STOPPED))

    assert (await notes_of(session_id))[-1] == STOPPED
    assert len(stub.requests) == 1
    [ended] = await events(actions.AGENT_SESSION_TURN_ENDED)
    assert ended.result_detail == {"outcome": "turn_stopped", "reason": None}


async def test_the_scan_alone_stops_a_running_turn_asked_to_stop(world, worker_sessions):
    stub, inventory, runner = world
    stub.script = [proposing("echo x")]
    runner = runner()
    session_id = await owed(world)
    await runner.offer(session_id)
    await pending()

    async with looping(tasks.scan_loop(runner, worker_sessions, every=0.2)):
        await add_row(session_id, "system", {"event": "stop_requested", "by": str(inventory.admin)})
        await until(noted(session_id, STOPPED))

    assert (await notes_of(session_id))[-1] == STOPPED


async def test_a_turn_a_restart_interrupted_fails_at_the_first_scan(world, worker_sessions):
    stub, _, runner = world
    call = {"id": "call_1", "name": "list_servers", "arguments": {}}
    session_id = await owed(world, ("assistant", {"text": None, "tool_calls": [call]}))

    async with looping(tasks.scan_loop(runner(), worker_sessions, every=3600)):
        await until(noted(session_id, {"event": "turn_failed", "reason": "interrupted"}), timeout=5)

    assert stub.requests == []


async def test_two_workers_answer_one_turn_once(world, worker_sessions):
    stub, _, runner = world
    stub.script = [{"text": "Hello."}, {"text": "Hello again."}]
    first, second = runner(), runner()
    session_id = await owed(world)

    async with looping(
        tasks.scan_loop(first, worker_sessions, every=0.2), tasks.scan_loop(second, worker_sessions, every=0.2)
    ):
        await until(replied(session_id))
        await asyncio.sleep(1)

    assert [role for role, _ in await roles_of(session_id)] == ["user", "assistant"]
    assert len(stub.requests) == 1


async def test_the_sweep_ends_idle_sessions_only(world, worker_sessions):
    stub, inventory, runner = world
    runner = runner()
    reply = ("assistant", {"text": "Hello.", "tool_calls": []})
    idle = await owed(world, reply)
    await idle_for(idle, 2)
    silent = await make_session(inventory.admin, await make_profile("silent", api_base=stub.url))
    await idle_for(silent, 2)
    fresh = await owed(world, reply, name="fresh")
    waiting = await owed(world, name="waiting")
    await idle_for(waiting, 2)

    async with looping(tasks.sweep_loop(runner, worker_sessions, idle_hours=1, every=3600)):
        await until(noted(silent, {"event": "session_ended", "reason": "idle"}))
        await until(noted(idle, {"event": "session_ended", "reason": "idle"}))

    assert await notes_of(idle) == [{"event": "session_ended", "reason": "idle"}]
    assert await ended_at(idle) is not None
    assert await ended_at(fresh) is None
    assert await ended_at(waiting) is None
    assert await notes_of(waiting) == []
    ended = await events(actions.AGENT_SESSION_ENDED)
    assert sorted(event.target_id for event in ended) == sorted([str(idle), str(silent)])
    assert {event.result_detail["reason"] for event in ended} == {"idle"}
    assert stub.requests == []


async def test_the_sweep_leaves_a_running_session_alone(world, worker_sessions):
    stub, _, runner = world
    stub.script = [proposing("echo x")]
    runner = runner()
    session_id = await owed(world)
    await runner.offer(session_id)
    await pending()
    await idle_for(session_id, 2)

    async with looping(tasks.sweep_loop(runner, worker_sessions, idle_hours=1, every=0.2)):
        await asyncio.sleep(1)

    assert await ended_at(session_id) is None
    assert not runner.running[session_id].done()


async def test_one_turn_at_a_time_answers_both_owed_sessions_in_turn(world, worker_sessions):
    stub, inventory, runner = world
    stub.script = [{"text": "Hello."}, {"text": "Hello."}]
    stub.delay = 1
    runner = runner(agent_max_turns=1)
    first = await owed(world)
    second = await owed(world, name="second")

    async with looping(tasks.scan_loop(runner, worker_sessions, every=3600)):
        await until(lambda: len(stub.requests) >= 1)
        await asyncio.sleep(0.5)
        assert len(stub.requests) == 1
        await until(replied(first))
        await until(replied(second))

    assert len(stub.requests) == 2


def test_the_sweep_takes_the_api_s_write_lock():
    assert tasks.WRITE_LOCK == sessions_service.WRITE_LOCK


async def test_the_process_answers_owed_turns_until_it_is_stopped(world, worker_sessions, valkey, tmp_path):
    stub, _, runner = world
    stub.script = [{"text": "Hello."}, {"text": "Hello again."}]
    heartbeat = tmp_path / "heartbeat"
    settings = runner().settings.model_copy(update={"agent_heartbeat_file": str(heartbeat)})
    scanned = await owed(world)
    stop = asyncio.Event()

    process = asyncio.create_task(serve(stop, settings, worker_sessions))
    await until(replied(scanned))
    pushed = await owed(world, name="pushed")
    await queue.push(pushed)
    await until(replied(pushed, "Hello again."))
    assert health.healthy(heartbeat) is True
    stop.set()
    await asyncio.wait_for(process, 10)


async def test_the_process_runs_write_ups_and_ends_cleanly_while_one_runs(world, worker_sessions, valkey, tmp_path):
    stub, inventory, runner = world
    slow = {"text": "Nothing is worth keeping.", "piece_delay": 0.5, "pieces": ["Nothing "] * 100}
    stub.policy = lambda messages: slow if messages[-1]["content"] == REQUEST else {"text": "It is up."}
    settings = runner().settings.model_copy(update={"agent_heartbeat_file": str(tmp_path / "heartbeat")})
    sessions = []
    for name in ("asked again", "left alone"):
        reply = ("assistant", {"text": "Done.", "tool_calls": []})
        session_id = await owed(world, reply, name=name)
        await end_tool_call(await make_tool_call(inventory.owner, "change", session_id), "run", "completed")
        await idle_for(session_id, 1)
        sessions.append(session_id)
    stop = asyncio.Event()

    def written_up(session_id, state: str, reason: str | None = None):
        async def check() -> bool:
            query = "SELECT count(*) FROM agent_write_ups WHERE session_id = :id AND state = :state"
            also = " AND reason IS NULL" if reason is None else f" AND reason = '{reason}'"
            return await as_role(query + also, {"id": session_id, "state": state}) == 1

        return check

    process = asyncio.create_task(serve(stop, settings, worker_sessions))
    for session_id in sessions:
        await until(written_up(session_id, "running"))
    asked, left = sessions
    await add_row(asked, "user", {"text": "And now?"}, user_id=inventory.admin)
    await queue.push(asked)
    await until(replied(asked, "It is up."))
    assert await written_up(asked, "stopped")()
    assert await written_up(left, "running")()
    stop.set()
    await asyncio.wait_for(process, 10)

    assert await written_up(left, "failed", "interrupted")()


def test_a_fresh_heartbeat_is_healthy(tmp_path):
    heartbeat = tmp_path / "heartbeat"
    heartbeat.touch()
    assert health.healthy(heartbeat) is True


def test_an_old_heartbeat_is_not(tmp_path):
    heartbeat = tmp_path / "heartbeat"
    heartbeat.touch()
    old = time.time() - 31
    os.utime(heartbeat, (old, old))
    assert health.healthy(heartbeat) is False


def test_no_heartbeat_is_not_healthy(tmp_path):
    assert health.healthy(tmp_path / "heartbeat") is False


async def test_the_heartbeat_loop_touches_the_file(tmp_path):
    heartbeat = tmp_path / "heartbeat"
    async with looping(tasks.heartbeat_loop(heartbeat, every=0.1)):
        await until(heartbeat.exists, timeout=2)
        old = time.time() - 60
        os.utime(heartbeat, (old, old))
        await until(lambda: health.healthy(heartbeat), timeout=2)


def test_the_worker_does_not_start_without_the_session_key():
    env = {name: value for name, value in os.environ.items() if name != "GATEWAY_SESSION_KEY"}
    result = subprocess.run(
        [sys.executable, "-m", "app.agents.worker"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 1
    assert "GATEWAY_SESSION_KEY" in result.stderr
