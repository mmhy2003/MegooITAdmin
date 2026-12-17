"""The platform watch: during an ACP turn the worker reads the session's tool calls as the gateway recorded them and its
usage count as the relay counted it. A turn sees only the rows made after it started, any pending row of the session
pauses its clock, and each tool call the agent reports takes one row: the same tool with the same arguments first,
else the oldest of the same tool."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from agents_helpers import ASK, make_session
from conftest import owner_session
from gateway_helpers import make_person
from sqlalchemy import text, update

from app.agents.acp_watch import WATCH_SECONDS, Watch, match
from app.agents.models import AgentSessionUsage
from app.agents.worker.store import ToolCallSeen

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _seen(tool: str, arguments: dict, seconds: int) -> ToolCallSeen:
    created_at = T0 + timedelta(seconds=seconds)
    return ToolCallSeen(id=uuid4(), tool=tool, arguments=arguments, state="run", created_at=created_at)


def test_the_watch_reads_every_two_seconds():
    assert WATCH_SECONDS == 2.0


def test_the_same_tool_and_arguments_win_oldest_first():
    other = _seen("get_server", {"server": "app-2"}, 0)
    first = _seen("get_server", {"server": "app-1"}, 1)
    second = _seen("get_server", {"server": "app-1"}, 2)
    rows = (other, first, second)

    assert match(rows, set(), "get_server", {"server": "app-1"}) == first.id


def test_different_arguments_fall_back_to_the_oldest_of_the_tool():
    listing = _seen("list_servers", {}, 0)
    oldest = _seen("get_server", {"server": "app-2"}, 1)
    newer = _seen("get_server", {"server": "app-3"}, 2)

    assert match((listing, oldest, newer), set(), "get_server", {"server": "app-1"}) == oldest.id


def test_a_linked_row_is_skipped():
    first = _seen("get_server", {"server": "app-1"}, 0)
    second = _seen("get_server", {"server": "app-1"}, 1)
    third = _seen("get_server", {"server": "app-9"}, 2)
    rows = (first, second, third)

    assert match(rows, {first.id}, "get_server", {"server": "app-1"}) == second.id
    assert match(rows, {first.id, second.id}, "get_server", {"server": "app-1"}) == third.id


def test_another_tool_or_none_left_gives_none():
    row = _seen("get_server", {"server": "app-1"}, 0)

    assert match((row,), set(), "list_servers", {}) is None
    assert match((row,), {row.id}, "get_server", {"server": "app-1"}) is None
    assert match((), set(), "get_server", {"server": "app-1"}) is None


def test_a_name_of_no_gateway_tool_links_by_arguments_when_one_row_has_them():
    listing = _seen("list_servers", {}, 0)
    arguments = {"server": "app-1", "command": "uptime"}
    command = _seen("run_command", arguments, 1)
    rows = (listing, command)

    assert match(rows, set(), "Run uptime on app-1", arguments) == command.id
    assert match(rows, {command.id}, "Run uptime on app-1", arguments) is None
    assert match(rows, set(), "Run uptime on app-1", {"command": "uptime"}) is None


def test_a_name_of_no_gateway_tool_links_nothing_when_two_rows_have_them():
    first = _seen("get_server", {"server": "app-1"}, 0)
    second = _seen("read_logs", {"server": "app-1"}, 1)

    assert match((first, second), set(), "Look at app-1", {"server": "app-1"}) is None


async def _session() -> object:
    user_id = await make_person("ada@example.com")
    return await make_session(user_id, None, ASK, backend="acp")


async def _tool_call(session_id, tool: str, arguments: dict, *, state: str = "run", created_at=None) -> object:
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
                "created_at": created_at or datetime.now(UTC),
            },
        )
        await session.commit()
    return call_id


async def test_rows_from_before_the_turn_are_left_out(clean_auth, worker_sessions):
    session_id = await _session()
    await _tool_call(session_id, "list_servers", {})
    watch = await Watch.start(worker_sessions, session_id)
    later = await _tool_call(session_id, "get_server", {"server": "app-1"})

    assert watch.rows == ()
    await watch.refresh()

    assert [row.id for row in watch.rows] == [later]


async def test_pending_is_any_pending_row_of_the_session(clean_auth, worker_sessions):
    session_id = await _session()
    earlier = await _tool_call(session_id, "run_command", {"command": "uptime"}, state="pending")
    watch = await Watch.start(worker_sessions, session_id)

    assert watch.pending is True
    assert watch.rows == ()

    async with owner_session() as session:
        await session.execute(text("UPDATE tool_calls SET state = 'run' WHERE id = :id"), {"id": earlier})
        await session.commit()
    await watch.refresh()
    assert watch.pending is False

    await _tool_call(session_id, "run_command", {"command": "df -h"}, state="pending")
    await watch.refresh()
    assert watch.pending is True


async def test_proposals_count_only_proposal_tools_of_this_turn(clean_auth, worker_sessions):
    session_id = await _session()
    await _tool_call(session_id, "run_command", {"command": "uptime"})
    watch = await Watch.start(worker_sessions, session_id)
    await _tool_call(session_id, "list_servers", {})
    await _tool_call(session_id, "run_command", {"command": "df -h"})
    await _tool_call(session_id, "read_file", {"path": "/etc/hosts"})
    await watch.refresh()

    assert watch.proposals == 2


async def test_usage_follows_the_count(clean_auth, worker_sessions):
    session_id = await _session()
    watch = await Watch.start(worker_sessions, session_id)
    assert watch.usage == (0, 0)

    async with owner_session() as session:
        session.add(AgentSessionUsage(session_id=session_id, input_tokens=120, output_tokens=45))
        await session.commit()
    await watch.refresh()
    assert watch.usage == (120, 45)

    async with owner_session() as session:
        await session.execute(
            update(AgentSessionUsage)
            .where(AgentSessionUsage.session_id == session_id)
            .values(input_tokens=300, output_tokens=80)
        )
        await session.commit()
    await watch.refresh()
    assert watch.usage == (300, 80)


async def test_link_takes_a_row_once(clean_auth, worker_sessions):
    session_id = await _session()
    watch = await Watch.start(worker_sessions, session_id)
    now = datetime.now(UTC)
    first = await _tool_call(session_id, "get_server", {"server": "app-1"}, created_at=now)
    second = await _tool_call(session_id, "get_server", {"server": "app-1"}, created_at=now + timedelta(seconds=1))
    await watch.refresh()

    assert watch.link("get_server", {"server": "app-1"}) == first
    assert watch.link("get_server", {"server": "app-1"}) == second
    assert watch.link("get_server", {"server": "app-1"}) is None
