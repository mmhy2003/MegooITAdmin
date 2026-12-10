"""A gateway that stopped while proposals waited ends them at its next start: each pending tool call becomes failed
with interrupted, with a tool_call.failed event, before the gateway takes a call."""

from approvals_helpers import make_tool_call, make_user
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import gateway_settings, running

from app.agents.models import ToolCall
from app.gateway.main import create_app


async def test_a_pending_tool_call_is_interrupted_at_the_start(clean_auth, gateway_sessions):
    person = await make_user("asker@example.com")
    pending = await make_tool_call(person, risk_class="change")

    async with running(create_app(gateway_settings(), sessions=gateway_sessions)):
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
    async with running(create_app(gateway_settings(), sessions=gateway_sessions)):
        pass

    async with running(create_app(gateway_settings(), sessions=gateway_sessions)):
        pass

    assert len(await events("tool_call.failed")) == 1
    async with owner_session() as session:
        assert (await session.get(ToolCall, pending)).detail == "interrupted"
