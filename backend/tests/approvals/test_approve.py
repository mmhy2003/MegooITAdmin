import json
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from uuid import UUID

import pyotp
from approvals_helpers import as_role, make_approval, make_tool_call
from auth_helpers import add_grant, code_for, events, make_group, make_server, make_user, other_client, sign_in
from sqlalchemy import select

from app.approvals.models import Approval
from app.core.db import SessionLocal

RECOVERY_CODE = "ABCD-EFGH-IJKL-MNOP"


@asynccontextmanager
async def person(api, clock, email: str, platform_role: str | None = None, recovery_codes: tuple[str, ...] = ()):
    """A signed-in browser of a new enrolled account named after the email: the account, its TOTP secret and the
    browser."""
    user, secret = await make_user(
        email=email, name=email.split("@")[0], platform_role=platform_role, recovery_codes=list(recovery_codes)
    )
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=email)
        yield user, secret, client


async def make_proposal(
    user_id: UUID, servers: list, risk_classes: list[str], *, arguments: dict | None = None
) -> UUID:
    """A run_command tool call of a new agent session of the person, one step per risk class, each on every server."""
    tool_call_id = await make_tool_call(user_id, max(risk_classes, key=STRICTNESS.index))
    await as_role(
        "UPDATE tool_calls SET arguments = CAST(:arguments AS jsonb) WHERE id = :id",
        {"id": tool_call_id, "arguments": json.dumps(arguments or {})},
    )
    for number, risk_class in enumerate(risk_classes, start=1):
        for server in servers:
            await make_approval(
                tool_call_id, server.id, f"step {number}", risk_class=risk_class, step=number, server_name=server.name
            )
    return tool_call_id


STRICTNESS = ["server_read", "change", "destructive"]


async def rows_of(tool_call_id: UUID) -> list[Approval]:
    async with SessionLocal() as session:
        query = select(Approval).where(Approval.tool_call_id == tool_call_id).order_by(Approval.step)
        return list((await session.scalars(query)).all())


async def set_policy(group_id: UUID, destructive_approval: str, own_session_approvals: bool = True) -> None:
    await as_role(
        "UPDATE server_groups SET destructive_approval = :value, own_session_approvals = :own WHERE id = :id",
        {"id": group_id, "value": destructive_approval, "own": own_session_approvals},
    )


async def approve(client, tool_call_id: UUID, code: str | None = None):
    return await client.post(f"/api/proposals/{tool_call_id}/approve", json={"code": code})


def wrong_code(secret: str, clock) -> str:
    """A 6-digit code that matches none of the steps the check accepts now."""
    accepted = {pyotp.TOTP(secret).at(clock.now + timedelta(seconds=d)) for d in (-30, 0, 30)}
    return next(c for c in (f"{n:06d}" for n in range(314159, 1_000_000)) if c not in accepted)


async def setup(api, clock, stack: AsyncExitStack, policy: str = "two_approvers_with_codes"):
    """A group with two servers and the given destructive rule, its two Admins, an Operator and the agent's person."""
    group = await make_group("production")
    await set_policy(group.id, policy)
    servers = [await make_server(group.id, "web-1"), await make_server(group.id, "web-2")]
    people = {}
    for email, role in [("ada@example.com", "admin"), ("abe@example.com", "admin"), ("otto@example.com", "operator")]:
        people[email.split("@")[0]] = await stack.enter_async_context(person(api, clock, email))
        await add_grant(people[email.split("@")[0]][0].id, group.id, role)
    sam = await make_user(email="sam@example.com", name="sam", platform_role=None)
    return group, servers, people, sam[0]


async def test_one_admin_approves_a_server_read_or_a_change_for_every_row(api, clock):
    async with AsyncExitStack() as stack:
        group, servers, people, sam = await setup(api, clock, stack)
        arguments = {"servers": ["web-1", "web-2"], "steps": ["a", "b"], "timeout_seconds": 30}
        change = await make_proposal(sam.id, servers, ["server_read", "change"], arguments=arguments)
        read = await make_proposal(sam.id, servers, ["server_read"])

        refused = await approve(people["otto"][2], change)
        assert (refused.status_code, refused.json()) == (403, {"detail": "forbidden"})
        bea, _, bea_client = await stack.enter_async_context(person(api, clock, "bea@example.com"))
        await add_grant(bea.id, (await make_group("staging")).id, "admin")
        hidden = await approve(bea_client, change)
        assert (hidden.status_code, hidden.json()) == (404, {"detail": "not_found"})
        assert {row.state for row in await rows_of(change)} == {"pending"}

        approved = await approve(people["ada"][2], change)
        assert approved.status_code == 200, approved.text
        assert approved.json()["id"] == str(change)
        assert approved.json()["state"] == "approved"
        rows = await rows_of(change)
        assert len(rows) == 4
        for row in rows:
            assert row.state == "approved"
            assert (row.approver_id, row.second_approver_id, row.second_factor_at) == (people["ada"][0].id, None, None)
            # 15 minutes, plus the timeouts of the three executions that may run before the last one.
            assert row.expires_at - row.approved_at == timedelta(minutes=15, seconds=30 * 3)

        async with person(api, clock, "olive@example.com", "owner") as (_, _, owner_client):
            by_owner = await approve(owner_client, read)
        assert by_owner.status_code == 200, by_owner.text
        for row in await rows_of(read):
            assert row.state == "approved"
            assert row.expires_at - row.approved_at == timedelta(minutes=15)

    (event,) = [e for e in await events("approval.granted") if e.context["tool_call_id"] == str(change)]
    assert (event.actor_id, event.actor_name) == (str(people["ada"][0].id), "ada")
    assert (event.target_type, event.target_id) == ("proposal", str(change))
    assert event.risk_class == "change"
    assert event.context["server_group_id"] == str(group.id)
    assert event.context["agent_session_id"] == str(
        await as_role("SELECT session_id FROM tool_calls WHERE id = :id", {"id": change})
    )
    assert event.result_detail == {"position": "only", "own_session": False, "code": False}


async def test_one_with_code_asks_for_a_right_code_and_counts_wrong_ones(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people, sam = await setup(api, clock, stack, "one_with_code")
        ada, secret, client = people["ada"]
        tool_call_id = await make_proposal(sam.id, servers, ["destructive"])

        missing = await approve(client, tool_call_id)
        assert (missing.status_code, missing.json()) == (422, {"detail": "code_required"})

        wrong = await approve(client, tool_call_id, wrong_code(secret, clock))
        assert (wrong.status_code, wrong.json()) == (401, {"detail": "wrong_code"})
        assert {row.state for row in await rows_of(tool_call_id)} == {"pending"}
        failed = await events("auth.mfa_failed")
        assert failed[-1].result_detail == {"reason": "wrong_code", "method": "totp"}

        right = await approve(client, tool_call_id, code_for(secret, clock.now))
        assert right.status_code == 200, right.text
        for row in await rows_of(tool_call_id):
            assert row.state == "approved"
            assert row.second_factor_at is not None
        (used,) = [e for e in await events("auth.mfa_used") if e.result_detail.get("purpose") == "approval"]
        assert used.result_detail == {"method": "totp", "purpose": "approval"}
        (granted,) = await events("approval.granted")
        assert granted.result_detail == {"position": "only", "own_session": False, "code": True}
        assert granted.risk_class == "destructive"

        clock.advance(seconds=30)
        other = await make_proposal(sam.id, servers, ["destructive"])
        for _ in range(4):
            response = await approve(client, other, wrong_code(secret, clock))
            assert (response.status_code, response.json()) == (401, {"detail": "wrong_code"})
        fifth = await approve(client, other, wrong_code(secret, clock))
        assert (fifth.status_code, fifth.json()) == (401, {"detail": "locked"})
        after = await approve(client, other, code_for(secret, clock.now))
        assert (after.status_code, after.json()) == (401, {"detail": "locked"})
        assert {row.state for row in await rows_of(other)} == {"pending"}


async def test_a_recovery_code_is_refused_as_a_wrong_code(api, clock):
    async with AsyncExitStack() as stack:
        group, servers, _, sam = await setup(api, clock, stack, "one_with_code")
        rae, _, client = await stack.enter_async_context(
            person(api, clock, "rae@example.com", recovery_codes=(RECOVERY_CODE,))
        )
        await add_grant(rae.id, group.id, "admin")
        tool_call_id = await make_proposal(sam.id, servers, ["destructive"])
        response = await approve(client, tool_call_id, RECOVERY_CODE)
        assert (response.status_code, response.json()) == (401, {"detail": "wrong_code"})
        assert {row.state for row in await rows_of(tool_call_id)} == {"pending"}
        left = await as_role("SELECT count(*) FROM recovery_codes WHERE user_id = :id", {"id": rae.id})
        assert left == 1


async def test_two_approvers_need_two_different_people_and_no_code(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people, sam = await setup(api, clock, stack, "two_approvers")
        tool_call_id = await make_proposal(sam.id, servers, ["destructive"], arguments={"servers": ["web-1", "web-2"]})

        first = await approve(people["ada"][2], tool_call_id)
        assert first.status_code == 200, first.text
        assert first.json()["state"] == "waiting"
        for row in await rows_of(tool_call_id):
            assert (row.state, row.approver_id, row.second_approver_id) == ("pending", people["ada"][0].id, None)
            assert row.expires_at - row.approved_at == timedelta(minutes=15)

        again = await approve(people["ada"][2], tool_call_id)
        assert (again.status_code, again.json()) == (409, {"detail": "second_approver_needed"})

        second = await approve(people["abe"][2], tool_call_id)
        assert second.status_code == 200, second.text
        assert second.json()["state"] == "approved"
        for row in await rows_of(tool_call_id):
            assert row.state == "approved"
            assert (row.approver_id, row.second_approver_id) == (people["ada"][0].id, people["abe"][0].id)
            assert row.second_factor_at is None
            assert row.expires_at - row.second_approved_at == timedelta(minutes=15, seconds=60)

    granted = await events("approval.granted")
    assert [e.result_detail["position"] for e in granted] == ["first", "second"]
    assert [e.result_detail["code"] for e in granted] == [False, False]


async def test_two_approvers_with_codes_need_a_code_each(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people, sam = await setup(api, clock, stack, "two_approvers_with_codes")
        tool_call_id = await make_proposal(sam.id, servers, ["destructive"])
        (_, ada_secret, ada_client), (_, abe_secret, abe_client) = people["ada"], people["abe"]

        missing = await approve(ada_client, tool_call_id)
        assert (missing.status_code, missing.json()) == (422, {"detail": "code_required"})
        first = await approve(ada_client, tool_call_id, code_for(ada_secret, clock.now))
        assert first.status_code == 200, first.text

        missing = await approve(abe_client, tool_call_id)
        assert (missing.status_code, missing.json()) == (422, {"detail": "code_required"})
        second = await approve(abe_client, tool_call_id, code_for(abe_secret, clock.now))
        assert second.status_code == 200, second.text
        for row in await rows_of(tool_call_id):
            assert row.state == "approved"
            assert row.second_factor_at is not None

    granted = await events("approval.granted")
    assert [(e.result_detail["position"], e.result_detail["code"]) for e in granted] == [
        ("first", True),
        ("second", True),
    ]


async def test_a_read_and_a_destructive_step_follow_the_destructive_rule_on_every_row(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people, sam = await setup(api, clock, stack, "two_approvers")
        tool_call_id = await make_proposal(sam.id, servers, ["server_read", "destructive"])

        assert (await approve(people["ada"][2], tool_call_id)).status_code == 200
        assert {row.state for row in await rows_of(tool_call_id)} == {"pending"}
        assert (await approve(people["abe"][2], tool_call_id)).status_code == 200
        rows = await rows_of(tool_call_id)
        assert {row.state for row in rows} == {"approved"}
        assert {row.second_approver_id for row in rows} == {people["abe"][0].id}


async def test_own_session_approvals_follow_the_groups_switch(api, clock):
    async with AsyncExitStack() as stack:
        group, servers, people, _ = await setup(api, clock, stack)
        ada, _, ada_client = people["ada"]

        allowed = await make_proposal(ada.id, servers, ["change"])
        response = await approve(ada_client, allowed)
        assert response.status_code == 200, response.text
        (granted,) = await events("approval.granted")
        assert granted.result_detail == {"position": "only", "own_session": True, "code": False}

        await set_policy(group.id, "two_approvers_with_codes", own_session_approvals=False)
        refused = await make_proposal(ada.id, servers, ["change"])
        response = await approve(ada_client, refused)
        assert (response.status_code, response.json()) == (403, {"detail": "own_session_not_allowed"})
        assert {row.state for row in await rows_of(refused)} == {"pending"}
        assert (await approve(people["abe"][2], refused)).status_code == 200


async def test_a_proposal_that_cannot_be_approved_any_more(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people, sam = await setup(api, clock, stack)
        client = people["ada"][2]

        withdrawn = await make_proposal(sam.id, servers, ["change"])
        await as_role(
            "UPDATE tool_calls SET state = 'failed', detail = 'caller_gone', finished_at = now() WHERE id = :id",
            {"id": withdrawn},
        )
        response = await approve(client, withdrawn)
        assert (response.status_code, response.json()) == (409, {"detail": "withdrawn"})

        expired = await make_tool_call(sam.id)
        for server in servers:
            await make_approval(expired, server.id, "uptime", server_name=server.name, expires_in="-1 minute")
        response = await approve(client, expired)
        assert (response.status_code, response.json()) == (409, {"detail": "expired"})

        removed_server = await make_server(servers[0].server_group_id, "web-3")
        removed = await make_proposal(sam.id, [servers[0], removed_server], ["change"])
        await as_role("DELETE FROM servers WHERE id = :id", {"id": removed_server.id})
        response = await approve(client, removed)
        assert (response.status_code, response.json()) == (409, {"detail": "server_removed"})

        decided = await make_proposal(sam.id, servers, ["change"])
        assert (await approve(client, decided)).status_code == 200
        response = await approve(people["abe"][2], decided)
        assert (response.status_code, response.json()) == (409, {"detail": "already_decided"})

        missing = await approve(client, UUID(int=1))
        assert (missing.status_code, missing.json()) == (404, {"detail": "not_found"})
