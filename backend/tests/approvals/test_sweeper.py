from uuid import UUID

from approvals_helpers import approve, as_role, make_approval, make_tool_call, make_user
from auth_helpers import events, make_group, make_server
from sqlalchemy import select

from app.approvals.models import Approval
from app.approvals.sweeper import sweep
from app.core.db import SessionLocal


async def states(tool_call_id: UUID) -> dict[str, tuple[str, bool]]:
    """Each row of the tool call by command: its state and whether it has a decision time."""
    async with SessionLocal() as session:
        rows = (await session.scalars(select(Approval).where(Approval.tool_call_id == tool_call_id))).all()
    return {row.command: (row.state, row.decided_at is not None) for row in rows}


async def test_the_sweep_expires_the_pending_rows_past_their_time_with_one_event_per_tool_call(clean_auth):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    tool_call_id = await make_tool_call(await make_user("sam@example.com"))
    for step, command in enumerate(["uptime", "df -h"], start=1):
        await make_approval(tool_call_id, server.id, command, step=step, server_name="web-1", expires_in="-1 minute")
    await make_approval(tool_call_id, server.id, "free -m", step=3, server_name="web-1")

    assert await sweep() == 2

    assert await states(tool_call_id) == {
        "uptime": ("expired", True),
        "df -h": ("expired", True),
        "free -m": ("pending", False),
    }
    [event] = await events("approval.expired")
    assert event.actor_type == "system"
    assert event.actor_name == "approvals"
    assert event.target_type == "proposal"
    assert event.target_id == str(tool_call_id)
    assert event.context == {"tool_call_id": str(tool_call_id), "server_group_id": str(group.id)}
    assert event.result_detail == {"approvals": 2}
    # Nothing is left to sweep.
    assert await sweep() == 0
    assert len(await events("approval.expired")) == 1


async def test_the_sweep_leaves_an_approved_row_past_its_time(clean_auth):
    group = await make_group("production")
    server = await make_server(group.id, "web-1")
    approver = await make_user("ada@example.com")
    tool_call_id = await make_tool_call(await make_user("sam@example.com"))
    approval_id = await make_approval(tool_call_id, server.id, "uptime", server_name="web-1", expires_in="-1 minute")
    await approve(approval_id, approver)

    assert await sweep() == 0

    assert await states(tool_call_id) == {"uptime": ("approved", True)}
    assert await events("approval.expired") == []


async def test_the_sweep_expires_a_withdrawn_proposal_past_its_time(clean_auth):
    tool_call_id = await make_tool_call(await make_user("sam@example.com"))
    # The server was removed since: the event names no group.
    await make_approval(tool_call_id, None, "uptime", server_name="web-1", expires_in="-1 minute")
    await as_role(
        "UPDATE tool_calls SET state = 'failed', detail = 'caller_gone' WHERE id = :id", {"id": tool_call_id}
    )

    assert await sweep() == 1

    assert await states(tool_call_id) == {"uptime": ("expired", True)}
    [event] = await events("approval.expired")
    assert event.context == {"tool_call_id": str(tool_call_id)}
