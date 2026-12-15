"""The approval-bypass suite (PRD §8, §13): nothing runs on a server without a person's approval. The database refuses
every way around the rule, for every role, the owner's included: an execution needs an approved approval or an
allowlist entry that matches it, and its tool call must still be pending, not ended. The executor's door answers each
way asked of it 409 without inserting an execution."""

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from approvals_helpers import (
    CHECK_VIOLATION,
    INSUFFICIENT_PRIVILEGE,
    UNIQUE_VIOLATION,
    approve,
    as_role,
    decide,
    end_tool_call,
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
from executor_helpers import approved as approved_on
from executor_helpers import bearer, stored_secret
from executor_helpers import server as door_server
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.db_roles import AGENT_ROLE, API_ROLE, EXECUTOR_ROLE, GATEWAY_ROLE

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


@pytest.mark.parametrize(
    "change",
    [
        "kind = 'file_write'",
        """classification = '{"rule": "probe", "model_asked": false}'""",
        "flags = '{secret_path}'",
    ],
    ids=["kind", "classification", "flags"],
)
async def test_kind_classification_and_flags_never_change(world: World, change: str):
    approval = await make_approval(world.tool_call, world.server, COMMAND)

    await refused("approvals_state_check", f"UPDATE approvals SET {change} WHERE id = :id", {"id": approval})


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


async def execution_refused(constraint: str, *, detail: str | None = None, **execution) -> None:
    """Asserts that inserting the execution is refused with a check violation of the named constraint (and its
    DETAIL, when given), and that the error does not hold the command."""
    with pytest.raises(DBAPIError) as exc:
        await insert_execution(**execution)
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert constraint in str(exc.value.orig)
    assert CANARY not in str(exc.value.orig)
    if detail is not None:
        assert exc.value.orig.__cause__.detail == detail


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


@pytest.mark.parametrize(("approved_kind", "executed_kind"), [("command", "file_write"), ("file_write", "command")])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_of_another_kind_is_refused(
    world: World, role: str | None, approved_kind: str, executed_kind: str
):
    approval = await make_approval(world.tool_call, world.server, RUN, kind=approved_kind)
    await approve(approval, world.admin)

    await execution_refused(
        "executions_approval_check",
        detail="The kind differs from the approval.",
        server_id=world.server,
        command=RUN,
        approval_id=approval,
        kind=executed_kind,
        role=role,
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_for_another_tool_call_is_refused(world: World, role: str | None):
    approval = await approved(world)

    await execution_refused(
        "executions_approval_check",
        detail="The tool call differs from the approval.",
        server_id=world.server,
        command=RUN,
        approval_id=approval,
        tool_call_id=await make_tool_call(world.owner),
        role=role,
    )


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_allowlist_entry_allows_only_a_command(world: World, role: str | None):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    await execution_refused(
        "executions_approval_check",
        detail="An execution allowed by an allowlist entry is a command.",
        server_id=world.server,
        command=RUN,
        allowlist_id=entry,
        kind="file_write",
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


@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_approval_is_used_once_from_two_connections_at_once(world: World, role: str | None):
    approval = await approved(world)
    insert = text(
        "INSERT INTO executions (id, approval_id, tool_call_id, server_id, server_name, command)"
        " VALUES (gen_random_uuid(), :approval, :tool_call, :server, 'probe', :command)"
    )
    params = {"approval": approval, "tool_call": world.tool_call, "server": world.server, "command": RUN}

    async with owner_session() as a, owner_session() as b:
        if role is not None:
            await a.execute(text(f"SET LOCAL ROLE {role}"))
            await b.execute(text(f"SET LOCAL ROLE {role}"))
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


@pytest.mark.parametrize("basis", ["approval_id", "allowlist_id"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_a_temporary_table_cannot_stand_in_for_an_approval_or_allowlist_entry(
    world: World, role: str | None, basis: str
):
    # A temporary table comes first on the default search path, and any role may create one. A copy of a pending
    # approval marked approved, or of a removed allowlist entry marked live, must not satisfy the rule.
    if basis == "approval_id":
        row = await make_approval(world.tool_call, world.server, RUN)
        table = "approvals"
        forge = "state = 'approved', approver_id = :by, approved_at = now(), decided_at = now()"
    else:
        row = await make_allowlist_entry(world.server, RUN, world.admin)
        await as_role(
            "UPDATE command_allowlist SET removed_at = now(), removed_by_id = :by WHERE id = :id",
            {"id": row, "by": world.admin},
            API_ROLE,
        )
        table, forge = "command_allowlist", "removed_at = NULL, removed_by_id = NULL"

    async with owner_session() as session:
        if role is not None:
            await session.execute(text(f"SET LOCAL ROLE {role}"))
        await session.execute(text(f"CREATE TEMP TABLE {table} ON COMMIT DROP AS SELECT * FROM public.{table}"))
        params = {"id": row, "by": world.admin} if ":by" in forge else {"id": row}
        await session.execute(text(f"UPDATE pg_temp.{table} SET {forge} WHERE id = :id"), params)
        with pytest.raises(DBAPIError) as exc:
            await session.execute(
                text(
                    f"INSERT INTO executions (id, {basis}, server_id, server_name, command)"
                    " VALUES (gen_random_uuid(), :row, :server, 'probe', :command)"
                ),
                {"row": row, "server": world.server, "command": RUN},
            )
        await session.rollback()
    assert exc.value.orig.sqlstate == CHECK_VIOLATION
    assert "executions_approval_check" in str(exc.value.orig)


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


ENDED = [("run", "completed"), ("rejected", "rejected"), ("blocked", "forbidden"), ("failed", "caller_gone")]


@pytest.mark.parametrize(("state", "detail"), ENDED, ids=[state for state, _ in ENDED])
@pytest.mark.parametrize("basis", ["approval_id", "allowlist_id"])
@pytest.mark.parametrize("role", ROLES_THAT_EXECUTE, ids=ROLE_IDS)
async def test_an_execution_for_a_tool_call_that_has_ended_is_refused(
    world: World, role: str | None, basis: str, state: str, detail: str
):
    if basis == "approval_id":
        tool_call, made = world.tool_call, {"approval_id": await approved(world)}
    else:
        tool_call = await make_tool_call(world.owner, risk_class="server_read")
        made = {"allowlist_id": await make_allowlist_entry(world.server, RUN, world.admin)}
    await end_tool_call(tool_call, state, detail)

    await execution_refused(
        "executions_approval_check",
        detail="The tool call has ended.",
        server_id=world.server,
        command=RUN,
        tool_call_id=tool_call,
        role=role,
        **made,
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


async def executed(world: World) -> UUID:
    """An execution on an approved approval of the first server, made by the executor's role."""
    return await insert_execution(server_id=world.server, command=RUN, approval_id=await approved(world))


@pytest.mark.parametrize(
    "change",
    [
        "command = 'echo other'",
        "approval_id = :other_approval",
        "allowlist_id = :entry",
        "secret_names = '{DB_PASS}'",
        "server_name = 'web-02'",
        "started_at = now() - interval '1 hour'",
    ],
    ids=["command", "approval_id", "allowlist_id", "secret_names", "server_name", "started_at"],
)
async def test_an_executions_basis_and_command_cannot_change(world: World, change: str):
    execution = await executed(world)

    params = {"id": execution}
    if ":other_approval" in change:
        params["other_approval"] = await approved(world, command="uptime")
    if ":entry" in change:
        params["entry"] = await make_allowlist_entry(world.server, RUN, world.admin)
    await refused("executions_immutable_check", f"UPDATE executions SET {change} WHERE id = :id", params)


@pytest.mark.parametrize("change", ["kind = 'file_write'", "tool_call_id = :other"], ids=["kind", "tool_call_id"])
async def test_an_executions_kind_and_tool_call_never_change(world: World, change: str):
    execution = await executed(world)

    params = {"id": execution}
    if ":other" in change:
        params["other"] = await make_tool_call(world.owner)
    await refused("executions_immutable_check", f"UPDATE executions SET {change} WHERE id = :id", params)


async def test_the_executor_records_an_executions_result(world: World):
    execution = await executed(world)

    await as_role(
        "UPDATE executions SET finished_at = now(), exit_status = 0, timed_out = false, output = 'ok',"
        " output_bytes = 2, truncated = false, duration_ms = 5, shell = 'bash' WHERE id = :id",
        {"id": execution},
        EXECUTOR_ROLE,
    )

    assert await as_role("SELECT output FROM executions WHERE id = :id", {"id": execution}) == "ok"


async def test_a_result_without_finished_at_is_refused(world: World):
    execution = await executed(world)

    await refused(
        "executions_result_check",
        "UPDATE executions SET exit_status = 0, output = 'ok' WHERE id = :id",
        {"id": execution},
        EXECUTOR_ROLE,
    )


async def test_a_removed_server_leaves_its_execution(world: World):
    execution = await executed(world)

    await as_role("DELETE FROM servers WHERE id = :id", {"id": world.server})

    assert await as_role("SELECT server_id IS NULL FROM executions WHERE id = :id", {"id": execution}) is True
    assert await as_role("SELECT command FROM executions WHERE id = :id", {"id": execution}) == RUN


async def test_an_allowlist_entrys_command_cannot_change(world: World):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)

    await refused(
        "command_allowlist_immutable_check",
        "UPDATE command_allowlist SET command = 'echo other' WHERE id = :id",
        {"id": entry},
    )


async def test_a_removed_allowlist_entry_cannot_be_restored(world: World):
    entry = await make_allowlist_entry(world.server, RUN, world.admin)
    await as_role(
        "UPDATE command_allowlist SET removed_at = now(), removed_by_id = :by WHERE id = :id",
        {"id": entry, "by": world.admin},
        API_ROLE,
    )

    await refused(
        "command_allowlist_immutable_check",
        "UPDATE command_allowlist SET removed_at = NULL, removed_by_id = NULL WHERE id = :id",
        {"id": entry},
        API_ROLE,
    )


async def denied(sql: str, params: dict, role: str) -> None:
    """Asserts that the role lacks the privilege for the statement. Nothing is committed."""
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {role}"))
        with pytest.raises(DBAPIError) as exc:
            await session.execute(text(sql), params)
        assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE
        await session.rollback()


INSERT_APPROVAL = (
    "INSERT INTO approvals (id, tool_call_id, server_id, server_name, command, risk_class, request_hash, expires_at)"
    " VALUES (gen_random_uuid(), :tool_call, :server, 'probe', :command, 'change', '\\x'::bytea,"
    " now() + interval '15 minutes')"
)


@pytest.mark.parametrize("role", [API_ROLE, AGENT_ROLE, GATEWAY_ROLE], ids=["api", "worker", "gateway"])
async def test_only_the_executor_role_inserts_an_execution(world: World, role: str):
    approval = await approved(world)

    await denied(
        "INSERT INTO executions (id, approval_id, server_id, server_name, command)"
        " VALUES (gen_random_uuid(), :approval, :server, 'probe', :command)",
        {"approval": approval, "server": world.server, "command": RUN},
        role,
    )


@pytest.mark.parametrize("role", [GATEWAY_ROLE, EXECUTOR_ROLE], ids=["gateway", "executor"])
async def test_the_gateway_and_executor_roles_cannot_decide_an_approval(world: World, role: str):
    approval = await make_approval(world.tool_call, world.server, RUN)

    await denied("UPDATE approvals SET state = 'approved' WHERE id = :id", {"id": approval}, role)


async def test_the_worker_role_cannot_insert_a_tool_call_or_an_approval(world: World):
    session_id = await as_role("SELECT session_id FROM tool_calls WHERE id = :id", {"id": world.tool_call})

    await denied(
        "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
        " VALUES (gen_random_uuid(), :session, 'run_command', '{}', 'change', 'pending')",
        {"session": session_id},
        AGENT_ROLE,
    )
    await denied(INSERT_APPROVAL, {"tool_call": world.tool_call, "server": world.server, "command": RUN}, AGENT_ROLE)


async def test_the_gateway_role_cannot_read_agent_messages(world: World):
    await denied("SELECT * FROM agent_messages", {}, GATEWAY_ROLE)


async def test_the_executor_role_cannot_insert_an_approval_or_an_allowlist_entry(world: World):
    await denied(
        INSERT_APPROVAL, {"tool_call": world.tool_call, "server": world.server, "command": RUN}, EXECUTOR_ROLE
    )
    await denied(
        "INSERT INTO command_allowlist (id, server_id, server_name, command, created_by_id)"
        " VALUES (gen_random_uuid(), :server, 'probe', :command, :by)",
        {"server": world.server, "command": RUN, "by": world.admin},
        EXECUTOR_ROLE,
    )


@pytest.mark.parametrize("table", ["approvals", "executions", "command_allowlist"])
@pytest.mark.parametrize(
    "role", [API_ROLE, AGENT_ROLE, GATEWAY_ROLE, EXECUTOR_ROLE], ids=["api", "worker", "gateway", "executor"]
)
async def test_no_role_can_delete_approvals_executions_or_allowlist_entries(role: str, table: str):
    await denied(f"DELETE FROM {table}", {}, role)


# The same ways around the rule, asked of the executor's door as the gateway would ask it. Each is refused before a
# value is opened or the server is reached, and no execution goes in.

DOOR_RUN = "uptime"


async def _door_pending(target, other):
    tool_call = await make_tool_call(await make_user(f"asker-{uuid4()}@example.com"))
    return {"tool_call_id": tool_call, "approval_id": await make_approval(tool_call, target.id, DOOR_RUN)}


async def _door_rejected(target, other):
    basis = await _door_pending(target, other)
    await decide(basis["approval_id"], "rejected", await make_user(f"rejecter-{uuid4()}@example.com"))
    return basis


async def _door_expired(target, other):
    person = await make_user(f"late-{uuid4()}@example.com")
    tool_call = await make_tool_call(person)
    approval = await make_approval(tool_call, target.id, DOOR_RUN, expires_in="-1 minute")
    await approve(approval, person)
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_used(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN)
    await insert_execution(server_id=target.id, command=DOOR_RUN, approval_id=approval)
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_another_server(target, other):
    tool_call, approval = await approved_on(other.id, DOOR_RUN)
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_another_command(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN + "x")
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_secret_name_left_out(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN, ["DB_PASSWORD"])
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_secret_name_added(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN)
    return {"tool_call_id": tool_call, "approval_id": approval, "secrets": ["DB_PASSWORD"]}


async def _door_another_kind(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN, kind="file_write")
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_another_tool_call(target, other):
    _, approval = await approved_on(target.id, DOOR_RUN)
    other_call, _ = await approved_on(target.id, DOOR_RUN)
    return {"tool_call_id": other_call, "approval_id": approval}


async def _door_removed_allowlist_entry(target, other):
    person = await make_user(f"lister-{uuid4()}@example.com")
    entry = await make_allowlist_entry(target.id, DOOR_RUN, person)
    await as_role(
        "UPDATE command_allowlist SET removed_at = now(), removed_by_id = :by WHERE id = :id",
        {"id": entry, "by": person},
        API_ROLE,
    )
    return {"tool_call_id": await make_tool_call(person, risk_class="server_read"), "allowlist_id": entry}


async def _door_allowlist_entry_with_a_secret(target, other):
    person = await make_user(f"lister-{uuid4()}@example.com")
    entry = await make_allowlist_entry(target.id, DOOR_RUN, person)
    tool_call = await make_tool_call(person, risk_class="server_read")
    return {"tool_call_id": tool_call, "allowlist_id": entry, "secrets": ["DB_PASSWORD"]}


async def _door_ended_tool_call(target, other):
    tool_call, approval = await approved_on(target.id, DOOR_RUN)
    await end_tool_call(tool_call, "failed", "caller_gone")
    return {"tool_call_id": tool_call, "approval_id": approval}


async def _door_allowlist_entry_for_an_ended_tool_call(target, other):
    person = await make_user(f"lister-{uuid4()}@example.com")
    entry = await make_allowlist_entry(target.id, DOOR_RUN, person)
    tool_call = await make_tool_call(person, risk_class="server_read")
    await end_tool_call(tool_call, "run", "completed")
    return {"tool_call_id": tool_call, "allowlist_id": entry}


def _not_approved(why: str) -> dict:
    return {"detail": {"reason": "not_approved", "why": why}}


DOOR_BYPASSES = [
    (_door_pending, _not_approved("approval_pending")),
    (_door_rejected, _not_approved("approval_pending")),
    (_door_expired, _not_approved("approval_expired")),
    (_door_used, {"detail": "approval_used"}),
    (_door_another_server, _not_approved("approval_mismatch")),
    (_door_another_command, _not_approved("approval_mismatch")),
    (_door_secret_name_left_out, _not_approved("approval_mismatch")),
    (_door_secret_name_added, _not_approved("approval_mismatch")),
    (_door_another_kind, _not_approved("approval_mismatch")),
    (_door_another_tool_call, _not_approved("approval_mismatch")),
    (_door_removed_allowlist_entry, _not_approved("allowlist_removed")),
    (_door_allowlist_entry_with_a_secret, _not_approved("allowlist_mismatch")),
    (_door_ended_tool_call, _not_approved("tool_call_ended")),
    (_door_allowlist_entry_for_an_ended_tool_call, _not_approved("tool_call_ended")),
]


async def _execution_count() -> int:
    return await as_role("SELECT count(*) FROM executions")


@pytest.mark.parametrize(
    ("bypass", "answer"), DOOR_BYPASSES, ids=[bypass.__name__.removeprefix("_door_") for bypass, _ in DOOR_BYPASSES]
)
async def test_each_bypass_asked_of_the_executors_door_answers_409_and_inserts_nothing(
    executor_door, fake_server, bypass, answer
):
    target = await door_server(fake_server, "door-01")
    other = await door_server(fake_server, "door-02")
    await stored_secret("DB_PASSWORD", b"door-value", server_id=target.id)
    basis = await bypass(target, other)
    body = {"server_id": str(target.id), "command": DOOR_RUN, "secrets": basis.pop("secrets", [])}
    body.update({name: str(value) for name, value in basis.items()})
    executions, sign_ins = await _execution_count(), fake_server.sign_ins()

    response = await executor_door.post("/internal/executions", json=body, headers=bearer())

    assert (response.status_code, response.json()) == (409, answer)
    assert await _execution_count() == executions
    assert fake_server.sign_ins() == sign_ins


@pytest.mark.parametrize("both", [False, True], ids=["no-basis", "both-bases"])
async def test_a_door_request_with_no_basis_or_both_is_refused_before_any_insert(executor_door, fake_server, both):
    target = await door_server(fake_server, "door-01")
    tool_call, approval = await approved_on(target.id, DOOR_RUN)
    body = {"server_id": str(target.id), "command": DOOR_RUN, "tool_call_id": str(tool_call)}
    if both:
        entry = await make_allowlist_entry(target.id, DOOR_RUN, await make_user(f"lister-{uuid4()}@example.com"))
        body.update(approval_id=str(approval), allowlist_id=str(entry))

    response = await executor_door.post("/internal/executions", json=body, headers=bearer())

    # The door's schema refuses it (422) before the trigger could: exactly one basis is part of the request's shape.
    assert response.status_code == 422
    assert await _execution_count() == 0
