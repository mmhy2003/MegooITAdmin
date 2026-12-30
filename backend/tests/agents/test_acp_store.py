"""What the worker's store reads and writes for an ACP turn, as the worker's role: the profile's agent name, the
session's tool calls and usage count by the columns the role may select, and the sandbox's audit events, which add no
row to the transcript."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from agents_helpers import ASK, make_session, make_write_up, transcript_of
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import make_person
from sqlalchemy import text

from app.agents import actions
from app.agents.driver import SandboxEnded, SandboxStarted
from app.agents.models import AgentMessage, AgentProfile, AgentSessionUsage
from app.agents.worker import store


async def _acp_profile() -> object:
    profile_id = uuid4()
    async with owner_session() as session:
        session.add(
            AgentProfile(
                id=profile_id,
                name="test agent",
                backend="acp",
                model=None,
                agent="test",
                timeout_seconds=600,
                max_commands=20,
                token_budget=2_000_000,
            )
        )
        await session.commit()
    return profile_id


async def _tool_call(session_id, tool: str, arguments: dict, state: str, created_at: datetime) -> object:
    call_id = uuid4()
    async with owner_session() as session:
        await session.execute(
            text(
                "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state, created_at)"
                " VALUES (:id, :session_id, :tool, CAST(:arguments AS jsonb), 'platform_read', :state, :created_at)"
            ),
            {
                "id": call_id,
                "session_id": session_id,
                "tool": tool,
                "arguments": json.dumps(arguments),
                "state": state,
                "created_at": created_at,
            },
        )
        await session.commit()
    return call_id


async def test_read_profile_gives_the_agents_name(clean_auth, worker_sessions):
    profile_id = await _acp_profile()

    async with worker_sessions() as db:
        profile = await store.read_profile(db, profile_id)

    assert profile is not None
    assert (profile.backend, profile.model, profile.agent) == ("acp", None, "test")


async def test_read_tool_calls_gives_the_sessions_rows_oldest_first(clean_auth, worker_sessions):
    user_id = await make_person("ada@example.com")
    session_id = await make_session(user_id, None, ASK, backend="acp")
    other_id = await make_session(user_id, None, ASK, backend="acp")
    now = datetime.now(UTC)
    second = await _tool_call(session_id, "get_server", {"server": "app-1"}, "failed", now)
    first = await _tool_call(session_id, "list_servers", {}, "run", now - timedelta(seconds=5))
    await _tool_call(other_id, "list_servers", {}, "run", now - timedelta(seconds=10))

    async with worker_sessions() as db:
        seen = await store.read_tool_calls(db, session_id)

    assert [call.id for call in seen] == [first, second]
    assert [(call.tool, call.arguments, call.state) for call in seen] == [
        ("list_servers", {}, "run"),
        ("get_server", {"server": "app-1"}, "failed"),
    ]
    assert seen[0].created_at == now - timedelta(seconds=5) and seen[1].created_at == now


async def test_read_usage_is_zero_without_a_row_and_the_row_otherwise(clean_auth, worker_sessions):
    user_id = await make_person("ada@example.com")
    session_id = await make_session(user_id, None, ASK, backend="acp")

    async with worker_sessions() as db:
        assert await store.read_usage(db, session_id) == (0, 0)

    async with owner_session() as session:
        session.add(AgentSessionUsage(session_id=session_id, input_tokens=120, output_tokens=45))
        await session.commit()

    async with worker_sessions() as db:
        assert await store.read_usage(db, session_id) == (120, 45)


async def test_read_totals_counts_the_write_ups_too(clean_auth, worker_sessions):
    user_id = await make_person("ada@example.com")
    session_id = await make_session(user_id, None, ASK, backend="acp")
    other_id = await make_session(user_id, None, ASK, backend="acp")
    async with owner_session() as session:
        reply = {"text": "Fixed.", "tool_calls": []}
        session.add(
            AgentMessage(
                session_id=session_id,
                role="assistant",
                content=reply,
                input_tokens=100,
                output_tokens=20,
                cost_microusd=300,
            )
        )
        await session.commit()
    # The same numbers as the message's: rows that look alike each count.
    await make_write_up(session_id, "done", input_tokens=100, output_tokens=20, cost_microusd=300)
    await make_write_up(session_id, "failed", input_tokens=7, output_tokens=5)
    await make_write_up(other_id, "done", input_tokens=1000, output_tokens=1000, cost_microusd=1000)

    async with worker_sessions() as db:
        assert await store.read_totals(db, session_id) == (207, 45, 600)


async def test_a_sandbox_event_is_audited_without_a_row(clean_auth, worker_sessions):
    user_id = await make_person("ada@example.com")
    session_id = await make_session(user_id, None, ASK, backend="acp")
    before = [(row.seq, row.role, row.content) for row in await transcript_of(session_id)]

    async with worker_sessions() as db:
        s = await store.read_session(db, session_id)
        await store.write_sandbox_event(db, s, SandboxStarted("test"))
        await store.write_sandbox_event(db, s, SandboxEnded("test", 0, "closed"))

    [started] = await events(actions.AGENT_SESSION_SANDBOX_STARTED)
    [ended] = await events(actions.AGENT_SESSION_SANDBOX_ENDED)
    assert started.result_detail == {"agent": "test"}
    assert ended.result_detail == {"agent": "test", "exit_code": 0, "reason": "closed"}
    for event in (started, ended):
        assert event.result == "success"
        assert event.actor_type == "agent" and event.actor_id == str(session_id)
        assert event.target_id == str(session_id)
    assert [(row.seq, row.role, row.content) for row in await transcript_of(session_id)] == before
