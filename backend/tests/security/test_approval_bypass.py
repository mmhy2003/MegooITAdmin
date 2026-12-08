"""The approval-bypass suite (PRD §8, §13): nothing runs on a server without a person's approval. The database refuses
every way around the rule, for every role, the owner's included."""

from dataclasses import dataclass
from uuid import UUID

import pytest
from approvals_helpers import (
    CHECK_VIOLATION,
    approve,
    as_role,
    decide,
    make_approval,
    make_group,
    make_server,
    make_tool_call,
    make_user,
    request_hash,
    sql_hash,
)
from sqlalchemy.exc import DBAPIError

from app.core.db_roles import API_ROLE

pytestmark = pytest.mark.usefixtures("clean_auth")

COMMAND = "systemctl restart nginx"


@dataclass(frozen=True)
class World:
    owner: UUID
    admin: UUID
    other_admin: UUID
    server: UUID
    other_server: UUID
    tool_call: UUID


@pytest.fixture
async def world() -> World:
    owner = await make_user("owner@example.com")
    group = await make_group("Web")
    return World(
        owner=owner,
        admin=await make_user("admin@example.com"),
        other_admin=await make_user("other-admin@example.com"),
        server=await make_server(group, "web-01"),
        other_server=await make_server(group, "web-02"),
        tool_call=await make_tool_call(owner),
    )


async def refused(constraint: str, sql: str, params: dict | None = None, role: str | None = None) -> None:
    """Asserts that the statement is refused with a check violation of the named constraint."""
    with pytest.raises(DBAPIError) as exc:
        await as_role(sql, params, role)
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert constraint in str(exc.value.orig)


@pytest.mark.parametrize("role", [API_ROLE, None], ids=["api", "owner"])
async def test_an_approval_cannot_be_inserted_as_approved(world: World, role: str | None):
    await refused(
        "approvals_state_check",
        "INSERT INTO approvals (id, tool_call_id, server_id, server_name, command, risk_class, request_hash, state,"
        " approver_id, approved_at, decided_at)"
        " VALUES (gen_random_uuid(), :tool_call, :server, 'web-01', :command, 'change',"
        " sha256('probe'), 'approved', :admin, now(), now())",
        {"tool_call": world.tool_call, "server": world.server, "command": COMMAND, "admin": world.admin},
        role,
    )


async def test_a_new_approval_gets_its_hash_from_the_database(world: World):
    approval = await make_approval(world.tool_call, world.server, COMMAND, ["DB_PASS"])

    assert await request_hash(approval) == await sql_hash(world.server, COMMAND, ["DB_PASS"])


async def test_the_hash_ignores_the_order_and_case_of_secret_names(world: World):
    assert await sql_hash(world.server, COMMAND, ["DB_PASS", "api_token"]) == await sql_hash(
        world.server, COMMAND, ["API_TOKEN", "db_pass"]
    )


@pytest.mark.parametrize("other", [COMMAND + "x", COMMAND + " ", COMMAND[:-1] + "X"])
async def test_the_hash_differs_for_a_command_one_character_or_a_trailing_space_apart(world: World, other: str):
    assert await sql_hash(world.server, COMMAND, ["DB_PASS"]) != await sql_hash(world.server, other, ["DB_PASS"])


@pytest.mark.parametrize("names", [["DB_PASS", "API_TOKEN"], []], ids=["added", "left-out"])
async def test_the_hash_differs_for_a_secret_name_added_or_left_out(world: World, names: list[str]):
    assert await sql_hash(world.server, COMMAND, ["DB_PASS"]) != await sql_hash(world.server, COMMAND, names)


async def test_the_hash_differs_for_another_server(world: World):
    assert await sql_hash(world.server, COMMAND, []) != await sql_hash(world.other_server, COMMAND, [])


@pytest.mark.parametrize("state", ["approved", "rejected", "expired", "replaced"])
@pytest.mark.parametrize(
    "change",
    ["state = 'pending'", "expires_at = now() + interval '1 hour'"],
    ids=["back-to-pending", "longer-expiry"],
)
async def test_a_decided_approval_cannot_change(world: World, state: str, change: str):
    approval = await make_approval(world.tool_call, world.server, COMMAND)
    if state == "approved":
        await approve(approval, world.admin)
    else:
        await decide(approval, state, world.admin)

    await refused(
        "approvals_state_check", f"UPDATE approvals SET {change} WHERE id = :id", {"id": approval}, API_ROLE
    )


@pytest.mark.parametrize(
    "change",
    [
        "command = 'systemctl stop nginx'",
        "server_id = :other_server",
        "secret_names = '{DB_PASS}'",
        "risk_class = 'server_read'",
        "request_hash = sha256('other')",
    ],
    ids=["command", "server_id", "secret_names", "risk_class", "request_hash"],
)
async def test_an_approvals_content_cannot_change(world: World, change: str):
    approval = await make_approval(world.tool_call, world.server, COMMAND)

    params = {"id": approval}
    if ":other_server" in change:
        params["other_server"] = world.other_server
    await refused("approvals_state_check", f"UPDATE approvals SET {change} WHERE id = :id", params)


async def test_a_removed_server_leaves_its_approval_with_no_server(world: World):
    approval = await make_approval(world.tool_call, world.server, COMMAND)

    await as_role("DELETE FROM servers WHERE id = :id", {"id": world.server})

    assert await as_role("SELECT server_id IS NULL FROM approvals WHERE id = :id", {"id": approval}) is True
    assert await as_role("SELECT server_name FROM approvals WHERE id = :id", {"id": approval}) == "probe"


async def destructive_approval(world: World) -> UUID:
    tool_call = await make_tool_call(world.owner, risk_class="destructive")
    return await make_approval(tool_call, world.server, "systemctl stop postgresql", risk_class="destructive")


async def test_a_destructive_approval_with_one_approver_and_no_second_factor_is_refused(world: World):
    approval = await destructive_approval(world)

    with pytest.raises(DBAPIError) as exc:
        await approve(approval, world.admin)
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert "approvals_destructive_check" in str(exc.value.orig)


async def test_a_destructive_approval_by_the_same_person_twice_is_refused(world: World):
    approval = await destructive_approval(world)

    with pytest.raises(DBAPIError) as exc:
        await approve(approval, world.admin, second_approver_id=world.admin)
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert "approvals_second_approver_check" in str(exc.value.orig)


async def test_a_destructive_approval_with_a_different_second_approver_passes(world: World):
    approval = await destructive_approval(world)

    await approve(approval, world.admin, second_approver_id=world.other_admin)

    assert await as_role("SELECT state FROM approvals WHERE id = :id", {"id": approval}) == "approved"


async def test_a_destructive_approval_with_a_second_factor_passes(world: World):
    approval = await destructive_approval(world)

    await approve(approval, world.admin, second_factor=True)

    assert await as_role("SELECT state FROM approvals WHERE id = :id", {"id": approval}) == "approved"


@pytest.mark.parametrize(
    "decision",
    [
        "rejected_by_id = NULL, reason = 'Not now'",
        "rejected_by_id = :admin, reason = NULL",
        "rejected_by_id = :admin, reason = ''",
    ],
    ids=["no-one", "no-reason", "empty-reason"],
)
async def test_a_rejection_needs_who_and_a_reason(world: World, decision: str):
    approval = await make_approval(world.tool_call, world.server, COMMAND)

    params = {"id": approval}
    if ":admin" in decision:
        params["admin"] = world.admin
    await refused(
        "approvals_rejected_check",
        f"UPDATE approvals SET state = 'rejected', {decision}, decided_at = now() WHERE id = :id",
        params,
        API_ROLE,
    )
