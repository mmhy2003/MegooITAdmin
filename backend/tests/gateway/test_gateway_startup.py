"""A gateway that stopped while proposals waited ends them at its next start: each pending tool call becomes failed
with interrupted, with a tool_call.failed event, before any listener of the gateway takes a call. The process also runs
one passage loop, for as long as its listeners serve."""

import asyncio

import pytest
from approvals_helpers import make_tool_call, make_user
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import gateway_settings, running

from app.agents.models import ToolCall
from app.gateway import __main__ as process
from app.gateway.main import create_app
from app.gateway.startup import end_interrupted


async def test_a_pending_tool_call_is_interrupted_at_the_start(clean_auth, gateway_sessions):
    person = await make_user("asker@example.com")
    pending = await make_tool_call(person, risk_class="change")

    assert await end_interrupted(gateway_sessions) == 1

    async with owner_session() as session:
        row = await session.get(ToolCall, pending)
    assert (row.state, row.detail) == ("failed", "interrupted")
    assert row.finished_at is not None
    [event] = await events("tool_call.failed")
    assert event.result == "failure"
    assert event.result_detail == {"tool": "run_command", "reason": "interrupted"}
    assert event.context["tool_call_id"] == str(pending)
    assert event.context["agent_session_id"] == str(row.session_id)
    assert (event.actor_type, event.actor_id) == ("agent", str(row.session_id))
    assert (event.on_behalf_of_id, event.on_behalf_of_name) == (str(person), "asker@example.com")
    assert event.risk_class == "change"


async def test_a_finished_tool_call_is_left_alone(clean_auth, gateway_sessions):
    person = await make_user("asker@example.com")
    pending = await make_tool_call(person)
    assert await end_interrupted(gateway_sessions) == 1

    assert await end_interrupted(gateway_sessions) == 0

    assert len(await events("tool_call.failed")) == 1
    async with owner_session() as session:
        assert (await session.get(ToolCall, pending)).detail == "interrupted"


async def test_the_process_ends_them_once_before_its_listeners_serve(clean_auth, gateway_sessions, monkeypatch):
    person = await make_user("asker@example.com")
    pending = await make_tool_call(person)
    states = []

    async def serve_all(servers, message):
        async with owner_session() as session:
            states.append((await session.get(ToolCall, pending)).state)
        raise RuntimeError(message)

    monkeypatch.setattr(process, "serve_all", serve_all)

    with pytest.raises(RuntimeError):
        await process.serve([], gateway_sessions)

    assert states == ["failed"]


@pytest.mark.parametrize("fails", [False, True], ids=["returns", "fails"])
async def test_the_process_runs_one_passage_loop_until_its_listeners_stop(
    clean_auth, gateway_sessions, monkeypatch, fails
):
    seen = []

    class Loop:
        def __init__(self, sessions):
            assert sessions is gateway_sessions

        async def run(self):
            seen.append("started")
            try:
                await asyncio.Event().wait()
            finally:
                seen.append("stopped")

    async def serve_all(servers, message):
        await asyncio.sleep(0.01)
        seen.append("served")
        if fails:
            raise RuntimeError(message)

    monkeypatch.setattr(process, "PassageLoop", Loop)
    monkeypatch.setattr(process, "serve_all", serve_all)

    if fails:
        with pytest.raises(RuntimeError):
            await process.serve([], gateway_sessions)
    else:
        await process.serve([], gateway_sessions)

    assert seen == ["started", "served", "stopped"]


async def test_a_listener_that_starts_leaves_a_pending_call_alone(clean_auth, gateway_sessions):
    """A second listener may start while the first already serves: a fresh proposal of the first must stay pending."""
    person = await make_user("asker@example.com")
    pending = await make_tool_call(person)

    async with running(create_app(gateway_settings(), sessions=gateway_sessions)):
        async with owner_session() as session:
            assert (await session.get(ToolCall, pending)).state == "pending"

    assert await events("tool_call.failed") == []
