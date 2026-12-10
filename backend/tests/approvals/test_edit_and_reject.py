import json
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from uuid import UUID

from approvals_helpers import as_role, make_approval, make_tool_call
from auth_helpers import add_grant, events, make_group, make_server, make_user, other_client, sign_in
from collector_helpers import pinned_server
from executor_helpers import bearer
from sqlalchemy import func, select

from app.approvals.models import Approval
from app.core.db import SessionLocal


@asynccontextmanager
async def person(api, clock, email: str, platform_role: str | None = None):
    """A signed-in browser of a new enrolled account named after the email: the account and the browser."""
    user, secret = await make_user(email=email, name=email.split("@")[0], platform_role=platform_role)
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=email)
        yield user, client


async def make_proposal(user_id: UUID, servers: list, commands: list[str], secret_names: tuple[str, ...] = ()) -> UUID:
    """A run_command tool call of a new agent session of the person, one change step per command on every server."""
    tool_call_id = await make_tool_call(user_id)
    arguments = {"servers": [server.name for server in servers], "steps": commands}
    await as_role(
        "UPDATE tool_calls SET arguments = CAST(:arguments AS jsonb) WHERE id = :id",
        {"id": tool_call_id, "arguments": json.dumps(arguments)},
    )
    for number, command in enumerate(commands, start=1):
        for server in servers:
            await make_approval(
                tool_call_id, server.id, command, secret_names, step=number, server_name=server.name
            )
    return tool_call_id


async def rows_of(tool_call_id: UUID) -> list[Approval]:
    async with SessionLocal() as session:
        query = select(Approval).where(Approval.tool_call_id == tool_call_id).order_by(Approval.created_at)
        return list((await session.scalars(query)).all())


async def db_now():
    async with SessionLocal() as session:
        return await session.scalar(select(func.now()))


async def edit(client, tool_call_id: UUID, step: int, command: str):
    return await client.post(f"/api/proposals/{tool_call_id}/steps/{step}/command", json={"command": command})


async def reject(client, tool_call_id: UUID, reason: str):
    return await client.post(f"/api/proposals/{tool_call_id}/reject", json={"reason": reason})


async def setup(api, clock, stack: AsyncExitStack):
    """A group with two servers in which one step needs one approver, its two Admins, an Operator, and the agent's
    person, signed in too."""
    group = await make_group("production")
    servers = [await make_server(group.id, "web-1"), await make_server(group.id, "web-2")]
    people = {}
    for email, role in [("ada@example.com", "admin"), ("abe@example.com", "admin"), ("otto@example.com", "operator")]:
        people[email.split("@")[0]] = await stack.enter_async_context(person(api, clock, email))
        await add_grant(people[email.split("@")[0]][0].id, group.id, role)
    people["sam"] = await stack.enter_async_context(person(api, clock, "sam@example.com"))
    return group, servers, people


async def test_an_edit_replaces_each_servers_row_of_the_step_and_restarts_the_proposal(api, clock):
    async with AsyncExitStack() as stack:
        group, servers, people = await setup(api, clock, stack)
        ada, client = people["ada"]
        tool_call_id = await make_proposal(people["sam"][0].id, servers, ["uptime", "df -h"], ("DB_PASSWORD",))
        # A first approval of two, given on every row: the edit clears it.
        await as_role(
            "UPDATE approvals SET approver_id = :p, approved_at = now() WHERE tool_call_id = :id",
            {"p": people["abe"][0].id, "id": tool_call_id},
        )
        before = {row.id: row for row in await rows_of(tool_call_id)}
        started = await db_now()

        response = await edit(client, tool_call_id, 2, "rm -rf /srv/x")

        assert response.status_code == 200, response.text
        step = response.json()["steps"][1]
        assert (step["command"], step["risk_class"]) == ("rm -rf /srv/x", "destructive")
        rows = await rows_of(tool_call_id)
        assert len(rows) == 6
        old = [row for row in rows if row.step == 2 and row.replaces_id is None]
        new = [row for row in rows if row.replaces_id is not None]
        assert {row.state for row in old} == {"replaced"}
        assert all(row.decided_at is not None for row in old)
        assert {row.replaces_id for row in new} == {row.id for row in old}
        for row in new:
            replaced = before[row.replaces_id]
            assert (row.edited_by_id, row.tool_call_id, row.step, row.kind) == (ada.id, tool_call_id, 2, "command")
            assert (row.server_id, row.server_name) == (replaced.server_id, replaced.server_name)
            assert (row.command, row.secret_names) == ("rm -rf /srv/x", ["DB_PASSWORD"])
            assert row.request_hash != replaced.request_hash
            assert (row.state, row.risk_class) == ("pending", "destructive")
            assert row.classification == {
                "rule": "rm_recursive",
                "model_asked": False,
                "model": None,
                "steered": False,
                "silent": None,
                "probabilities": None,
            }
            assert row.flags == []
        live = [row for row in rows if row.state != "replaced"]
        assert len(live) == 4
        for row in live:
            assert (row.approver_id, row.approved_at) == (None, None)
            assert row.state == "pending"
            assert started + timedelta(minutes=15) <= row.expires_at <= await db_now() + timedelta(minutes=15)

        unknown = await edit(client, tool_call_id, 1, "frobnicate --now /srv/.env")
        assert unknown.status_code == 200, unknown.text
        step_one = [row for row in await rows_of(tool_call_id) if row.step == 1 and row.state != "replaced"]
        assert {row.risk_class for row in step_one} == {"change"}
        assert {row.classification["rule"] for row in step_one} == {"unknown_command"}
        assert {row.classification["model_asked"] for row in step_one} == {False}
        assert {tuple(row.flags) for row in step_one} == {("secret_path",)}

    first, second = await events("approval.edited")
    assert (first.actor_id, first.actor_name, first.result) == (str(ada.id), "ada", "success")
    assert (first.target_type, first.target_id) == ("proposal", str(tool_call_id))
    assert first.context["server_group_id"] == str(group.id)
    assert first.change == {"command": {"before": "df -h", "after": "rm -rf /srv/x"}}
    assert first.result_detail == {"step": 2, "risk_class": "destructive", "rule": "rm_recursive"}
    assert first.risk_class == "destructive"
    assert second.change == {"command": {"before": "uptime", "after": "frobnicate --now /srv/.env"}}


async def test_a_forbidden_edit_is_refused_with_its_rule_and_recorded(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people = await setup(api, clock, stack)
        tool_call_id = await make_proposal(people["sam"][0].id, servers, ["uptime"])
        before = await rows_of(tool_call_id)

        response = await edit(people["ada"][1], tool_call_id, 1, "rm -rf /")

        assert response.status_code == 422, response.text
        assert response.json() == {"detail": {"reason": "forbidden", "rule": "rm_root"}}
        after = await rows_of(tool_call_id)
        assert [(row.id, row.state, row.command) for row in after] == [(row.id, "pending", "uptime") for row in before]
    (event,) = await events("approval.edited")
    assert event.result == "failure"
    assert event.result_detail == {"step": 1, "reason": "forbidden", "rule": "rm_root"}
    assert event.change == {"command": {"before": "uptime", "after": "rm -rf /"}}


async def test_an_edit_that_cannot_be_made(api, clock):
    async with AsyncExitStack() as stack:
        _, servers, people = await setup(api, clock, stack)
        sam, client = people["sam"][0], people["ada"][1]

        built = await make_proposal(sam.id, servers[:1], ['{"path":"/etc/hosts"}'])
        await as_role("UPDATE tool_calls SET tool = 'read_file' WHERE id = :id", {"id": built})
        response = await edit(client, built, 1, "uptime")
        assert (response.status_code, response.json()) == (409, {"detail": "not_editable"})

        proposal = await make_proposal(sam.id, servers, ["uptime"])
        response = await edit(people["otto"][1], proposal, 1, "uptime -p")
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
        response = await edit(client, proposal, 2, "uptime -p")
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
        for bad in ["", "a\x00b", "x" * 16385]:
            response = await edit(client, proposal, 1, bad)
            assert response.status_code == 422, response.text

        await as_role(
            "UPDATE tool_calls SET state = 'failed', detail = 'caller_gone', finished_at = now() WHERE id = :id",
            {"id": proposal},
        )
        response = await edit(client, proposal, 1, "uptime -p")
        assert (response.status_code, response.json()) == (409, {"detail": "withdrawn"})

        decided = await make_proposal(sam.id, servers, ["uptime"])
        assert (await client.post(f"/api/proposals/{decided}/approve", json={})).status_code == 200
        response = await edit(client, decided, 1, "uptime -p")
        assert (response.status_code, response.json()) == (409, {"detail": "already_decided"})

        expired = await make_tool_call(sam.id)
        await make_approval(expired, servers[0].id, "uptime", server_name="web-1", expires_in="-1 minute")
        response = await edit(client, expired, 1, "uptime -p")
        assert (response.status_code, response.json()) == (409, {"detail": "expired"})


async def test_a_step_that_an_allowlist_entry_covers_on_some_servers_cannot_be_edited(api, clock):
    """The covered servers have no row to replace: they would run the old command while the others run the new one."""
    async with AsyncExitStack() as stack:
        _, servers, people = await setup(api, clock, stack)
        sam, client = people["sam"][0], people["ada"][1]
        proposal = await make_proposal(sam.id, servers, ["uptime", "df -h"])
        await as_role(
            "DELETE FROM approvals WHERE tool_call_id = :id AND step = 1 AND server_id = :server",
            {"id": proposal, "server": servers[0].id},
        )
        before = await rows_of(proposal)

        response = await edit(client, proposal, 1, "uptime -p")

        assert (response.status_code, response.json()) == (409, {"detail": "allowlisted"})
        assert [(row.id, row.state, row.command) for row in await rows_of(proposal)] == [
            (row.id, row.state, row.command) for row in before
        ]
        assert await events("approval.edited") == []
        response = await edit(client, proposal, 2, "df -hT")
        assert response.status_code == 200, response.text


async def test_the_old_command_cannot_run_on_the_edited_approval(api, clock, executor_door, fake_server):
    async with person(api, clock, "ada@example.com") as (ada, client):
        target = await pinned_server(fake_server, "web-01")
        await add_grant(ada.id, target.server_group_id, "admin")
        sam, _ = await make_user(email="sam@example.com", name="sam", platform_role=None)
        tool_call_id = await make_proposal(sam.id, [target], ["echo old"])

        assert (await edit(client, tool_call_id, 1, "echo new")).status_code == 200
        approved = await client.post(f"/api/proposals/{tool_call_id}/approve", json={})
        assert approved.status_code == 200, approved.text
        (new,) = [row for row in await rows_of(tool_call_id) if row.state == "approved"]

    body = {
        "server_id": str(target.id),
        "command": "echo old",
        "tool_call_id": str(tool_call_id),
        "approval_id": str(new.id),
    }
    response = await executor_door.post("/internal/executions", json=body, headers=bearer())
    assert (response.status_code, response.json()) == (
        409,
        {"detail": {"reason": "not_approved", "why": "approval_mismatch"}},
    )


async def test_the_admin_and_the_sessions_own_person_reject_with_a_reason(api, clock):
    async with AsyncExitStack() as stack:
        group, servers, people = await setup(api, clock, stack)
        sam, sam_client = people["sam"]
        by_admin = await make_proposal(sam.id, servers, ["uptime", "df -h"])
        by_sam = await make_proposal(sam.id, servers, ["uptime"])

        refused = await reject(people["otto"][1], by_admin, "No")
        assert (refused.status_code, refused.json()) == (403, {"detail": "forbidden"})
        for empty in ["", "   ", "x" * 501]:
            response = await reject(people["ada"][1], by_admin, empty)
            assert response.status_code == 422, response.text
        assert {row.state for row in await rows_of(by_admin)} == {"pending"}

        response = await reject(people["ada"][1], by_admin, "  Not during business hours  ")
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "rejected"
        for row in await rows_of(by_admin):
            assert (row.state, row.rejected_by_id) == ("rejected", people["ada"][0].id)
            assert row.reason == "Not during business hours"
            assert row.decided_at is not None

        again = await reject(people["abe"][1], by_admin, "No")
        assert (again.status_code, again.json()) == (409, {"detail": "already_decided"})

        response = await reject(sam_client, by_sam, "I asked for the wrong server")
        assert response.status_code == 200, response.text
        assert {(row.state, row.rejected_by_id) for row in await rows_of(by_sam)} == {("rejected", sam.id)}

        withdrawn = await make_proposal(sam.id, servers, ["uptime"])
        await as_role(
            "UPDATE tool_calls SET state = 'failed', detail = 'caller_gone', finished_at = now() WHERE id = :id",
            {"id": withdrawn},
        )
        response = await reject(people["ada"][1], withdrawn, "No")
        assert (response.status_code, response.json()) == (409, {"detail": "withdrawn"})
        missing = await reject(people["ada"][1], UUID(int=1), "No")
        assert (missing.status_code, missing.json()) == (404, {"detail": "not_found"})

    first, second = await events("approval.rejected")
    assert (first.actor_name, first.reason, first.result) == ("ada", "Not during business hours", "success")
    assert (first.target_type, first.target_id) == ("proposal", str(by_admin))
    assert first.context["server_group_id"] == str(group.id)
    assert first.risk_class == "change"
    assert (second.actor_name, second.reason) == ("sam", "I asked for the wrong server")
