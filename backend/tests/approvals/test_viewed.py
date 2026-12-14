import asyncio
from contextlib import AsyncExitStack
from uuid import UUID

from approvals_helpers import as_role, make_approval, make_tool_call
from auth_helpers import add_grant, events, make_group, make_server, signed_in
from sqlalchemy import select

from app.approvals.models import ProposalView
from app.core.db import SessionLocal


async def viewed(client, tool_call_id: UUID):
    return await client.post(f"/api/proposals/{tool_call_id}/viewed")


async def views_of(tool_call_id: UUID) -> list[UUID]:
    async with SessionLocal() as session:
        query = select(ProposalView.user_id).where(ProposalView.tool_call_id == tool_call_id)
        return list((await session.scalars(query)).all())


async def setup(api, clock, stack: AsyncExitStack):
    """A group with two servers, its Admin, the agent's person, and a waiting proposal of the person with a change
    step on one server and a destructive one on the other."""
    group = await make_group("production")
    web, db = await make_server(group.id, "web-1"), await make_server(group.id, "db-1")
    ada = await stack.enter_async_context(signed_in(api, clock, "ada@example.com"))
    await add_grant(ada[0].id, group.id, "admin")
    sam = await stack.enter_async_context(signed_in(api, clock, "sam@example.com"))
    await add_grant(sam[0].id, group.id, "operator")
    tool_call_id = await make_tool_call(sam[0].id)
    await make_approval(tool_call_id, web.id, "uptime", server_name=web.name)
    await make_approval(tool_call_id, db.id, "rm -rf /srv/x", step=2, risk_class="destructive", server_name=db.name)
    return group, ada, sam, tool_call_id


async def test_the_first_view_while_waiting_records_one_event(api, clock):
    async with AsyncExitStack() as stack:
        group, (ada, client), (sam, _), tool_call_id = await setup(api, clock, stack)

        response = await viewed(client, tool_call_id)

        assert (response.status_code, response.content) == (204, b"")
        assert await views_of(tool_call_id) == [ada.id]
    [event] = await events("approval.viewed")
    assert (event.actor_type, event.actor_id, event.actor_name) == ("human", str(ada.id), "ada")
    assert (event.target_type, event.target_id) == ("proposal", str(tool_call_id))
    assert event.risk_class == "destructive"
    session_id = await as_role("SELECT session_id FROM tool_calls WHERE id = :id", {"id": tool_call_id})
    assert event.context == {
        "tool_call_id": str(tool_call_id),
        "agent_session_id": str(session_id),
        "server_group_id": str(group.id),
    }
    assert (event.auth_method, event.mfa, event.result) == ("password", True, "success")
    assert event.result_detail == {"may_approve": True, "own_session": False}


async def test_the_sessions_own_person_view_says_own_session(api, clock):
    async with AsyncExitStack() as stack:
        _, _, (sam, client), tool_call_id = await setup(api, clock, stack)

        assert (await viewed(client, tool_call_id)).status_code == 204

    [event] = await events("approval.viewed")
    assert event.actor_id == str(sam.id)
    assert event.result_detail == {"may_approve": False, "own_session": True}


async def test_an_auditors_view_says_may_approve_false(api, clock):
    async with AsyncExitStack() as stack:
        _, _, _, tool_call_id = await setup(api, clock, stack)
        aud, client = await stack.enter_async_context(signed_in(api, clock, "aud@example.com", "auditor"))

        assert (await viewed(client, tool_call_id)).status_code == 204

    [event] = await events("approval.viewed")
    assert event.actor_id == str(aud.id)
    assert event.result_detail == {"may_approve": False, "own_session": False}


async def test_a_repeat_records_nothing(api, clock):
    async with AsyncExitStack() as stack:
        _, (_, client), _, tool_call_id = await setup(api, clock, stack)

        assert (await viewed(client, tool_call_id)).status_code == 204
        assert (await viewed(client, tool_call_id)).status_code == 204

    assert len(await events("approval.viewed")) == 1


async def test_after_a_decision_or_when_lapsed_nothing_is_recorded(api, clock):
    async with AsyncExitStack() as stack:
        group, (ada, client), (sam, _), rejected = await setup(api, clock, stack)
        response = await client.post(f"/api/proposals/{rejected}/reject", json={"reason": "Not now"})
        assert response.status_code == 200, response.text
        server = await make_server(group.id, "web-2")
        lapsed = await make_tool_call(sam.id)
        await make_approval(lapsed, server.id, "uptime", server_name=server.name, expires_in="-1 minute")

        for tool_call_id in (rejected, lapsed):
            assert (await viewed(client, tool_call_id)).status_code == 204
            assert await views_of(tool_call_id) == []

    assert await events("approval.viewed") == []


async def test_a_proposal_the_person_may_not_read_is_404(api, clock):
    async with AsyncExitStack() as stack:
        _, _, _, tool_call_id = await setup(api, clock, stack)
        other = await make_group("staging")
        bea, client = await stack.enter_async_context(signed_in(api, clock, "bea@example.com"))
        await add_grant(bea.id, other.id, "admin")

        for proposal_id in (tool_call_id, UUID(int=1)):
            response = await viewed(client, proposal_id)
            assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
        assert await views_of(tool_call_id) == []

    assert await events("approval.viewed") == []


async def test_two_posts_at_once_record_one_event(api, clock):
    async with AsyncExitStack() as stack:
        _, (ada, client), _, tool_call_id = await setup(api, clock, stack)

        responses = await asyncio.gather(viewed(client, tool_call_id), viewed(client, tool_call_id))

        assert [response.status_code for response in responses] == [204, 204]
        assert await views_of(tool_call_id) == [ada.id]

    assert len(await events("approval.viewed")) == 1
