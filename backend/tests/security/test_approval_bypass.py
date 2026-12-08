"""The approval-bypass suite (PRD §8, §13): nothing runs on a server without a person's approval. The database refuses
every way around the rule, for every role, the owner's included."""

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from approvals_helpers import (
    CHECK_VIOLATION,
    UNIQUE_VIOLATION,
    approve,
    as_role,
    decide,
    insert_execution,
    make_allowlist_entry,
    make_approval,
    make_group,
    make_server,
    make_tool_call,
    make_user,
    request_hash,
    sql_hash,
)
from conftest import owner_session
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.db_roles import API_ROLE, EXECUTOR_ROLE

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


# The command of the execution tests. A refusal's detail never holds it, so a log of the error cannot leak it.
RUN = "echo canary-7f3a"
CANARY = "canary-7f3a"

ROLES_THAT_EXECUTE = [EXECUTOR_ROLE, None]
ROLE_IDS = ["executor", "owner"]


async def execution_refused(constraint: str, **execution) -> None:
    """Asserts that inserting the execution is refused with a check violation of the named constraint, and that the
    error does not hold the command."""
    with pytest.raises(DBAPIError) as exc:
        await insert_execution(**execution)
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert constraint in str(exc.value.orig)
    assert CANARY not in str(exc.value.orig)


async def approved(world: World, command: str = RUN, secret_names: list[str] | None = None) -> UUID:
    approval = await make_approval(world.tool_call, world.server, command, secret_names or [])
    await approve(approval, world.admin)
    return approval


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_with_no_basis_is_refused(world: World, role: str | None):
    await execution_refused("executions_basis_check", server_id=world.server, command=RUN, role=role)


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_with_both_bases_is_refused(world: World, role: str | None):
    approval = await approved(world)
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    await execution_refused(
        "executions_basis_check",
        server_id=world.server,
        command=RUN,
        approval_id=approval,
        allowlist_id=entry,
        role=role,
    )


@pytest.mark.parametrize("basis", ["approval_id", "allowlist_id"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_naming_a_missing_approval_or_allowlist_entry_is_refused(
    world: World, role: str | None, basis: str
):
    await execution_refused(
        "executions_approval_check", server_id=world.server, command=RUN, role=role, **{basis: uuid4()}
    )


@pytest.mark.parametrize("state", ["pending", "rejected", "expired", "replaced"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_an_undecided_or_refused_approval_is_refused(world: World, role: str | None, state: str):
    approval = await make_approval(world.tool_call, world.server, RUN)
    if state != "pending":
        await decide(approval, state, world.admin)

    await execution_refused(
        "executions_approval_check", server_id=world.server, command=RUN, approval_id=approval, role=role
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_an_approval_past_its_expiry_is_refused(world: World, role: str | None):
    approval = await make_approval(world.tool_call, world.server, RUN, expires_in="-1 minute")
    await approve(approval, world.admin)

    await execution_refused(
        "executions_approval_check", server_id=world.server, command=RUN, approval_id=approval, role=role
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_another_server_is_refused(world: World, role: str | None):
    approval = await approved(world)

    await execution_refused(
        "executions_approval_check", server_id=world.other_server, command=RUN, approval_id=approval, role=role
    )


@pytest.mark.parametrize("other", [RUN[:-1] + "b", RUN + " "], ids=["one-character", "trailing-space"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_of_another_command_is_refused(world: World, role: str | None, other: str):
    approval = await approved(world)

    await execution_refused(
        "executions_approval_check", server_id=world.server, command=other, approval_id=approval, role=role
    )


@pytest.mark.parametrize("names", [["DB_PASS", "API_TOKEN"], []], ids=["added", "left-out"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_with_a_secret_name_added_or_left_out_is_refused(
    world: World, role: str | None, names: list[str]
):
    approval = await approved(world, secret_names=["DB_PASS"])

    await execution_refused(
        "executions_approval_check",
        server_id=world.server,
        command=RUN,
        secret_names=names,
        approval_id=approval,
        role=role,
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_approval_is_used_once(world: World, role: str | None):
    approval = await approved(world)
    await insert_execution(server_id=world.server, command=RUN, approval_id=approval, role=role)

    with pytest.raises(IntegrityError) as exc:
        await insert_execution(server_id=world.server, command=RUN, approval_id=approval, role=role)
    assert exc.value.orig.sqlstate == UNIQUE_VIOLATION
    assert "executions_approval_id_key" in str(exc.value.orig)


async def test_an_approval_is_used_once_from_two_connections_at_once(world: World):
    approval = await approved(world)
    insert = text(
        "INSERT INTO executions (id, approval_id, server_id, server_name, command)"
        " VALUES (gen_random_uuid(), :approval, :server, 'probe', :command)"
    )
    params = {"approval": approval, "server": world.server, "command": RUN}

    async with owner_session() as a, owner_session() as b:
        await a.execute(text(f"SET LOCAL ROLE {EXECUTOR_ROLE}"))
        await b.execute(text(f"SET LOCAL ROLE {EXECUTOR_ROLE}"))
        await a.execute(insert, params)
        second = asyncio.create_task(b.execute(insert, params))
        await asyncio.sleep(0.2)
        assert not second.done()  # b waits on a's uncommitted row
        await a.commit()

        with pytest.raises(IntegrityError) as exc:
            await second
        assert "executions_approval_id_key" in str(exc.value.orig)
        await b.rollback()


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_an_approval_whose_server_was_removed_is_refused(world: World, role: str | None):
    approval = await approved(world)
    await as_role("DELETE FROM servers WHERE id = :id", {"id": world.server})

    # The BEFORE trigger runs before the foreign key, so the rule refuses it first.
    await execution_refused(
        "executions_approval_check", server_id=world.server, command=RUN, approval_id=approval, role=role
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_a_removed_allowlist_entry_is_refused(world: World, role: str | None):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)
    await as_role(
        "UPDATE command_allowlist SET removed_at = now(), removed_by_id = :by WHERE id = :id",
        {"id": entry, "by": world.admin},
        API_ROLE,
    )

    await execution_refused(
        "executions_approval_check", server_id=world.server, command=RUN, allowlist_id=entry, role=role
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_an_allowlist_entry_of_another_server_is_refused(world: World, role: str | None):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    await execution_refused(
        "executions_approval_check", server_id=world.other_server, command=RUN, allowlist_id=entry, role=role
    )


@pytest.mark.parametrize("other", [RUN[:-1] + "b", RUN + " "], ids=["one-character", "trailing-space"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_of_another_command_than_its_allowlist_entry_is_refused(
    world: World, role: str | None, other: str
):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    await execution_refused(
        "executions_approval_check", server_id=world.server, command=other, allowlist_id=entry, role=role
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_on_an_allowlist_entry_that_names_a_secret_is_refused(world: World, role: str | None):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    await execution_refused(
        "executions_approval_check",
        server_id=world.server,
        command=RUN,
        secret_names=["DB_PASS"],
        allowlist_id=entry,
        role=role,
    )


async def execution_exists(execution: UUID) -> bool:
    return await as_role("SELECT EXISTS (SELECT 1 FROM executions WHERE id = :id)", {"id": execution})


@pytest.mark.parametrize(
    "names", [["DB_PASS", "api_token"], ["API_TOKEN", "db_pass"]], ids=["same", "other-order-and-case"]
)
async def test_an_execution_on_an_approved_matching_approval_is_let_in(world: World, names: list[str]):
    approval = await approved(world, secret_names=["DB_PASS", "api_token"])

    execution = await insert_execution(
        server_id=world.server, command=RUN, secret_names=names, approval_id=approval
    )

    assert await execution_exists(execution) is True


async def test_an_execution_on_a_live_matching_allowlist_entry_is_let_in(world: World):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    execution = await insert_execution(server_id=world.server, command=RUN, allowlist_id=entry)

    assert await execution_exists(execution) is True
