"""The per-server allowlist: the Owner and the group's Admins keep a server's exact read commands, which the gateway
then runs without an approval."""

import pytest
from auth_helpers import add_grant, events, make_group, make_server, signed_in
from conftest import owner_session
from gateway_helpers import call, fake_server_in, gateway_with_executor, make_inventory, mcp_client
from sqlalchemy import select

from app.approvals.models import AllowlistEntry, Approval, Execution

OWNER = "owner@example.com"
ADMIN = "admin@example.com"
ASKED = {"reason": "Check the box", "expected_effect": "Nothing changes", "undo": "Nothing to undo"}


def url(server_id) -> str:
    return f"/api/servers/{server_id}/allowlist"


@pytest.fixture
async def server():
    group = await make_group("staging")
    return await make_server(group.id, "web-1")


async def test_the_groups_admin_adds_lists_and_removes_an_entry(api, clock, server):
    async with signed_in(api, clock, ADMIN) as (admin, client):
        await add_grant(admin.id, server.server_group_id, "admin")
        added = await client.post(url(server.id), json={"command": "uptime"})
        listed = await client.get(url(server.id))
        removed = await client.delete(f"{url(server.id)}/{added.json()['id']}")
        after = await client.get(url(server.id))

    assert added.status_code == 201, added.text
    entry = added.json()
    assert (entry["command"], entry["created_by"]) == ("uptime", "admin")
    assert listed.json() == [entry]
    assert removed.status_code == 204
    assert after.json() == []
    async with owner_session() as session:
        row = await session.get(AllowlistEntry, entry["id"])
        assert (row.server_name, row.created_by_id, row.removed_by_id) == ("web-1", admin.id, admin.id)
        assert row.removed_at is not None


async def test_the_owner_adds_entries_and_the_list_is_newest_first(api, clock, server):
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        first = await client.post(url(server.id), json={"command": "uptime"})
        second = await client.post(url(server.id), json={"command": "df -h"})
        listed = await client.get(url(server.id))

    assert (first.status_code, second.status_code) == (201, 201)
    assert [entry["command"] for entry in listed.json()] == ["df -h", "uptime"]


async def test_an_operator_gets_403_and_an_admin_of_another_group_does_not_see_the_server(api, clock, server):
    other = await make_group("production")
    async with signed_in(api, clock, "operator@example.com") as (operator, operator_client):
        await add_grant(operator.id, server.server_group_id, "operator")
        operator_add = await operator_client.post(url(server.id), json={"command": "uptime"})
        operator_list = await operator_client.get(url(server.id))
    async with signed_in(api, clock, "other@example.com") as (stranger, stranger_client):
        await add_grant(stranger.id, other.id, "admin")
        stranger_add = await stranger_client.post(url(server.id), json={"command": "uptime"})

    assert (operator_add.status_code, operator_list.status_code) == (403, 403)
    assert stranger_add.status_code == 404
    assert await events("allowlist.added") == []


@pytest.mark.parametrize(
    ("command", "detail"),
    [
        ("systemctl restart nginx", {"reason": "not_a_server_read"}),
        ("rm -rf /", {"reason": "not_a_server_read"}),
        ("cat /srv/.env", {"reason": "secret_path"}),
    ],
)
async def test_only_a_read_without_a_secret_path_is_taken(api, clock, server, command, detail):
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(url(server.id), json={"command": command})

    assert response.status_code == 422, response.text
    body = response.json()["detail"]
    assert body.items() >= detail.items()
    if detail["reason"] == "not_a_server_read":
        assert body["rule"]
    assert await events("allowlist.added") == []


async def test_a_command_with_a_nul_or_too_long_gets_422(api, clock, server):
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        responses = [
            await client.post(url(server.id), json={"command": command}) for command in ("", "up\x00time", "a" * 16385)
        ]

    assert [response.status_code for response in responses] == [422, 422, 422]


async def test_a_duplicate_gets_409_and_after_removal_the_command_is_taken_again(api, clock, server):
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        first = await client.post(url(server.id), json={"command": "uptime"})
        again = await client.post(url(server.id), json={"command": "uptime"})
        await client.delete(f"{url(server.id)}/{first.json()['id']}")
        removed_again = await client.delete(f"{url(server.id)}/{first.json()['id']}")
        readded = await client.post(url(server.id), json={"command": "uptime"})

    assert (again.status_code, again.json()) == (409, {"detail": "exists"})
    assert removed_again.status_code == 404
    assert readded.status_code == 201
    assert readded.json()["id"] != first.json()["id"]


async def test_an_unknown_entry_or_one_of_another_server_gets_404(api, clock, server):
    neighbour = await make_server(server.server_group_id, "web-2")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        entry = (await client.post(url(neighbour.id), json={"command": "uptime"})).json()
        unknown = await client.delete(f"{url(server.id)}/00000000-0000-0000-0000-000000000000")
        elsewhere = await client.delete(f"{url(server.id)}/{entry['id']}")

    assert (unknown.status_code, elsewhere.status_code) == (404, 404)
    assert await events("allowlist.removed") == []


async def test_a_windows_server_gets_409(api, clock):
    group = await make_group("desktops")
    windows = await make_server(group.id, "desk-1", os="windows")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(url(windows.id), json={"command": "uptime"})

    assert (response.status_code, response.json()) == (409, {"detail": "not_an_ssh_server"})


async def test_adding_and_removing_record_events_with_the_command(api, clock, server):
    async with signed_in(api, clock, OWNER, "owner") as (owner, client):
        entry = (await client.post(url(server.id), json={"command": "uptime"})).json()
        await client.delete(f"{url(server.id)}/{entry['id']}")

    for action in ("allowlist.added", "allowlist.removed"):
        (event,) = await events(action)
        assert (event.actor_id, event.result, event.mfa) == (str(owner.id), "success", True)
        assert (event.target_type, event.target_id, event.target_name) == ("server", str(server.id), "web-1")
        assert event.context["server_group_id"] == str(server.server_group_id)
        assert event.result_detail == {"command": "uptime", "entry_id": entry["id"]}


@pytest.fixture
async def world(api, gateway_sessions, executor_sessions, executor, fake_server):
    inventory = await make_inventory()
    first = await fake_server_in(fake_server, inventory.staging.server_group_id, "app-1")
    async with gateway_with_executor(gateway_sessions, executor_sessions) as gateway_url:
        yield gateway_url, inventory, first


async def test_the_gateway_runs_an_added_command_without_an_approval(api, clock, world):
    gateway_url, inventory, first = world
    async with signed_in(api, clock, "keeper@example.com", "owner") as (_, client):
        entry = (await client.post(url(first.id), json={"command": "uptime"})).json()

    async with mcp_client(gateway_url, inventory.admin_token) as session:
        is_error, answer = await call(session, "run_command", {**ASKED, "servers": ["app-1"], "command": "uptime"})

    assert not is_error, answer
    assert answer["outcome"] == "run"
    async with owner_session() as session:
        assert (await session.scalars(select(Approval))).all() == []
        [execution] = (await session.scalars(select(Execution))).all()
    assert str(execution.allowlist_id) == entry["id"]
