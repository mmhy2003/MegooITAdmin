"""A proposal before it waits: its servers resolved, its plan checked, the allowlist read, and the tool call recorded
with one approval per step and server and the event approval.requested, all in one transaction. Run as the gateway's
role, as an Admin of staging, which holds web-1 and a second Linux server, web-2."""

from dataclasses import replace
from uuid import UUID

import pytest
from approvals_helpers import as_role, make_allowlist_entry, sql_hash
from auth_helpers import add_grant, events, make_group, make_server
from conftest import owner_session
from gateway_helpers import make_inventory
from sqlalchemy import select, text
from vault_helpers import make_secret

from app.agents.models import ToolCall
from app.approvals.models import Approval
from app.audit import AuditChainBusy, RiskClass, Source
from app.gateway import proposals
from app.gateway.classifier import Classification
from app.gateway.dispatch import ToolRefused, ToolSpec
from app.gateway.identity import identify
from app.gateway.proposals import Blocked, Plan, Step
from app.gateway.tools.common import classified_step, resolve_servers, rules_step
from app.gateway.tools.servers import GetServerArgs

SOURCE = Source(ip="127.0.0.1")
SPEC = ToolSpec(name="run_command", description="", arguments=GetServerArgs, risk_class=RiskClass.CHANGE)
SENT = {"servers": ["web-1", "web-2"], "steps": ["uptime", "rm -rf /tmp/x"], "reason": "Look"}


@pytest.fixture
async def world(clean_auth, gateway_sessions):
    inventory = await make_inventory()
    second = await make_server(inventory.staging.server_group_id, "web-2", address="10.20.30.43")
    async with gateway_sessions() as db:
        identity = await identify(db, inventory.admin_session)
    return gateway_sessions, inventory, identity, second


def plan_of(servers, *steps: Step) -> Plan:
    return Plan(
        group_id=servers[0].server_group_id,
        servers=tuple(servers),
        steps=steps,
        reason="The disk fills up",
        expected_effect="Space is freed",
        undo="Nothing to undo",
        timeout_seconds=60,
        output_limit_bytes=32 * 1024,
        shape=lambda ran: {},
    )


async def grant(secret_id: UUID, server_id: UUID) -> None:
    await as_role(
        "INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :s, :v)",
        {"s": secret_id, "v": server_id},
    )


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list((await session.scalars(select(ToolCall))).all())


async def approvals() -> list[Approval]:
    async with owner_session() as session:
        return list((await session.scalars(select(Approval).order_by(Approval.step, Approval.server_name))).all())


async def resolve(world, refs):
    sessions, _, identity, _ = world
    async with sessions() as db:
        return await resolve_servers(db, identity.access, refs)


# resolve_servers


async def test_servers_are_resolved_in_run_order(world):
    _, inventory, _, second = world

    servers = await resolve(world, ["WEB-2", str(inventory.staging.id)])

    assert [server.id for server in servers] == [inventory.staging.id, second.id]


async def test_servers_of_two_groups_are_refused(world):
    sessions, inventory, _, _ = world
    qa = await make_group("qa")
    await make_server(qa.id, "qa-1")
    await add_grant(inventory.admin, qa.id, "admin")

    with pytest.raises(ToolRefused) as refused:
        async with sessions() as db:
            identity = await identify(db, inventory.admin_session)  # the access now holds qa
            await resolve_servers(db, identity.access, ["web-1", "qa-1"])

    assert (refused.value.reason, refused.value.blocked) == ("servers_in_several_groups", False)


async def test_a_windows_server_is_refused(world):
    _, inventory, _, _ = world
    await make_server(inventory.staging.server_group_id, "win-1", os="windows")

    with pytest.raises(ToolRefused) as refused:
        await resolve(world, ["web-1", "win-1"])

    assert refused.value.reason == "not_a_linux_server"
    assert refused.value.server.name == "win-1"


async def test_a_hidden_server_is_refused_as_not_found_and_blocked(world):
    _, inventory, _, _ = world

    with pytest.raises(ToolRefused) as refused:
        await resolve(world, ["web-1", "db-1"])

    assert (refused.value.reason, refused.value.blocked) == ("server_not_found", True)
    assert refused.value.server.id == inventory.production.id


# The steps


async def test_a_classified_step_keeps_the_rules_alone_class_and_flags_a_secret_path():
    step = await classified_step(2, "cat /srv/app/.env", ("db_pass",), None, True)

    assert (step.number, step.kind, step.command) == (2, "command", "cat /srv/app/.env")
    assert step.secret_names == ("db_pass",)
    assert (step.classification.risk_class, step.rules_class) == (RiskClass.SERVER_READ, RiskClass.SERVER_READ)
    assert (step.flags, step.editable) == (("secret_path",), True)


async def test_a_rules_step_of_a_file_write_is_a_change_flagged_by_its_path():
    step = await rules_step(1, "file_write", '{"as_root":false,"content":"x","path":"/srv/.env"}', path="/srv/.env")

    assert (step.kind, step.classification.risk_class, step.rules_class) == (
        "file_write",
        RiskClass.CHANGE,
        RiskClass.CHANGE,
    )
    assert (step.classification.model_asked, step.flags, step.editable) == (False, ("secret_path",), False)
    assert step.secret_names == ()


async def test_a_rules_step_of_a_command_is_classed_by_the_rules_alone_and_flagged_by_its_path():
    step = await rules_step(1, "command", "head -c 65536 -- /etc/shadow", path="/etc/shadow")

    assert (step.kind, step.classification.risk_class, step.classification.model_asked) == (
        "command",
        RiskClass.SERVER_READ,
        False,
    )
    assert step.flags == ("secret_path",)


# check


async def test_check_blocks_a_secret_not_allowed_on_one_server(world):
    sessions, inventory, identity, second = world
    secret = await make_secret("db_pass", inventory.staging.server_group_id, env_var="DB_PASS")
    await grant(secret, inventory.staging.id)
    plan = plan_of(
        [inventory.staging, second],
        await classified_step(1, "uptime", (), None, True),
        await classified_step(2, "psql -c 'select 1'", ("db_pass",), None, True),
    )

    async with sessions() as db:
        with pytest.raises(Blocked) as blocked:
            await proposals.check(db, identity, plan)

    assert (blocked.value.reason, blocked.value.secret, blocked.value.rule) == ("secret_not_allowed", "db_pass", None)
    assert blocked.value.server.id == second.id


async def test_check_passes_a_secret_allowed_on_every_server(world):
    sessions, inventory, identity, second = world
    secret = await make_secret("db_pass", inventory.staging.server_group_id, env_var="DB_PASS")
    await grant(secret, inventory.staging.id)
    await grant(secret, second.id)
    plan = plan_of([inventory.staging, second], await classified_step(1, "psql", ("DB_PASS",), None, True))

    async with sessions() as db:
        assert await proposals.check(db, identity, plan) is None


async def pending_calls(session_id: UUID, count: int) -> None:
    for _ in range(count):
        await as_role(
            "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state)"
            " VALUES (gen_random_uuid(), :session, 'run_command', '{}', 'change', 'pending')",
            {"session": session_id},
        )


async def test_check_refuses_a_sixth_pending_proposal(world):
    sessions, inventory, identity, _ = world
    plan = plan_of([inventory.staging], await classified_step(1, "uptime", (), None, True))
    await pending_calls(inventory.admin_session, 4)
    async with sessions() as db:
        assert await proposals.check(db, identity, plan) is None

    await pending_calls(inventory.admin_session, 1)
    async with sessions() as db:
        with pytest.raises(ToolRefused) as refused:
            await proposals.check(db, identity, plan)

    assert (refused.value.reason, refused.value.blocked) == ("too_many_proposals", False)


# allowlisted


async def test_allowlisted_uses_a_live_entry_for_a_rules_alone_server_read_without_secrets(world):
    sessions, inventory, _, second = world
    entry = await make_allowlist_entry(inventory.staging.id, "uptime", inventory.admin)
    await make_allowlist_entry(second.id, "Uptime", inventory.admin)  # not the same command
    removed = await make_allowlist_entry(second.id, "df -h", inventory.admin)
    await as_role(
        "UPDATE command_allowlist SET removed_at = now(), removed_by_id = :by WHERE id = :id",
        {"id": removed, "by": inventory.admin},
    )
    model_raised = replace(
        await classified_step(2, "df -h", (), None, True),
        classification=Classification(RiskClass.CHANGE, "model", model_asked=True, probabilities=None),
    )
    plan = plan_of([inventory.staging, second], await classified_step(1, "uptime", (), None, True), model_raised)

    async with sessions() as db:
        found = await proposals.allowlisted(db, plan)

    assert found == {(1, inventory.staging.id): entry}


async def test_allowlisted_never_covers_a_secret_a_change_a_secret_path_or_a_file_write(world):
    sessions, inventory, _, _ = world
    server = inventory.staging.id
    write = '{"as_root":false,"content":"x","path":"/a"}'
    for command in ("uptime", "systemctl restart nginx", "cat /srv/.env", write):
        await make_allowlist_entry(server, command, inventory.admin)
    plan = plan_of(
        [inventory.staging],
        await classified_step(1, "uptime", ("db_pass",), None, True),
        await classified_step(2, "systemctl restart nginx", (), None, True),
        await classified_step(3, "cat /srv/.env", (), None, True),
        await rules_step(4, "file_write", write, path="/a"),
    )

    async with sessions() as db:
        assert await proposals.allowlisted(db, plan) == {}


# record


async def test_record_writes_the_tool_call_its_approvals_and_the_event(world):
    sessions, inventory, identity, second = world
    entry = await make_allowlist_entry(inventory.staging.id, "uptime", inventory.admin)
    plan = plan_of(
        [inventory.staging, second],
        await classified_step(1, "uptime", (), None, True),
        await classified_step(2, "rm -rf /tmp/x", ("db_pass",), None, True),
    )
    async with sessions() as db:
        found = await proposals.allowlisted(db, plan)
    assert found == {(1, inventory.staging.id): entry}

    async with sessions() as db:
        tool_call_id = await proposals.record(db, identity, SPEC, SENT, plan, found, SOURCE)

    [row] = await tool_calls()
    assert (row.id, row.session_id, row.tool, row.state, row.detail, row.finished_at) == (
        tool_call_id,
        inventory.admin_session,
        "run_command",
        "pending",
        None,
        None,
    )
    assert (row.risk_class, row.arguments) == ("destructive", SENT)
    rows = await approvals()
    assert [(a.step, a.server_name, a.server_id, a.command, a.secret_names) for a in rows] == [
        (1, "web-2", second.id, "uptime", []),
        (2, "web-1", inventory.staging.id, "rm -rf /tmp/x", ["db_pass"]),
        (2, "web-2", second.id, "rm -rf /tmp/x", ["db_pass"]),
    ]
    assert {(a.tool_call_id, a.state, a.kind) for a in rows} == {(tool_call_id, "pending", "command")}
    assert [a.risk_class for a in rows] == ["server_read", "destructive", "destructive"]
    for approval in rows:
        assert approval.request_hash == await sql_hash(approval.server_id, approval.command, approval.secret_names)
    assert rows[0].classification == {
        "rule": "read_list",
        "model_asked": False,
        "model": None,
        "steered": False,
        "silent": None,
        "probabilities": None,
    }
    assert rows[1].classification["rule"] == "rm_recursive"
    assert {tuple(a.flags) for a in rows} == {()}

    [event] = await events("approval.requested")
    assert (event.actor_type, event.actor_id) == ("agent", str(inventory.admin_session))
    assert (event.on_behalf_of_id, event.on_behalf_of_name) == (str(inventory.admin), "admin@example.com")
    assert event.context == {
        "agent_session_id": str(inventory.admin_session),
        "tool_call_id": str(tool_call_id),
        "server_group_id": str(inventory.staging.server_group_id),
    }
    assert event.target_type is None
    assert (event.risk_class, event.result) == ("destructive", "success")
    assert event.result_detail == {
        "tool": "run_command",
        "steps": [
            {
                "step": 1,
                "kind": "command",
                "command": "uptime",
                "servers": ["web-2"],
                "allowlisted": ["web-1"],
                "risk_class": "server_read",
                "rule": "read_list",
                "flags": [],
            },
            {
                "step": 2,
                "kind": "command",
                "command": "rm -rf /tmp/x",
                "servers": ["web-1", "web-2"],
                "allowlisted": [],
                "risk_class": "destructive",
                "rule": "rm_recursive",
                "flags": [],
            },
        ],
        "secret_names": ["db_pass"],
        "reason": "The disk fills up",
        "expected_effect": "Space is freed",
        "undo": "Nothing to undo",
    }


async def test_a_file_write_is_recorded_with_its_kind_flags_and_edits(world):
    sessions, inventory, identity, _ = world
    write = '{"as_root":true,"edits":[{"new":"B=2","old":"B=1"}],"path":"/srv/.env"}'
    plan = plan_of([inventory.staging], await rules_step(1, "file_write", write, path="/srv/.env"))

    async with sessions() as db:
        await proposals.record(db, identity, SPEC, {"path": "/srv/.env"}, plan, {}, SOURCE)

    [approval] = await approvals()
    assert (approval.kind, approval.command, approval.risk_class, approval.flags) == (
        "file_write",
        write,
        "change",
        ["secret_path"],
    )
    assert approval.classification["rule"] == "file_write"
    [event] = await events("approval.requested")
    [step] = event.result_detail["steps"]
    assert (step["kind"], step["path"], step["as_root"], step["edits"], step["flags"]) == (
        "file_write",
        "/srv/.env",
        True,
        [{"new": "B=2", "old": "B=1"}],
        ["secret_path"],
    )
    assert "command" not in step
    assert (event.target_type, event.target_id) == ("server", str(inventory.staging.id))


async def test_the_classification_holds_probabilities_as_whole_percents(world):
    sessions, inventory, identity, _ = world
    asked = Classification(
        RiskClass.CHANGE,
        "model",
        model_asked=True,
        probabilities={"server_read": 0.104, "change": 0.786, "destructive": 0.11},
        model="probe-model-1",
    )
    step = replace(await classified_step(1, "frobnicate", (), None, True), classification=asked)

    async with sessions() as db:
        await proposals.record(db, identity, SPEC, {}, plan_of([inventory.staging], step), {}, SOURCE)

    [approval] = await approvals()
    assert approval.classification == {
        "rule": "model",
        "model_asked": True,
        "model": "probe-model-1",
        "steered": False,
        "silent": None,
        "probabilities": {"server_read": 10, "change": 79, "destructive": 11},
    }


async def test_everything_allowlisted_records_the_pending_call_and_no_event(world):
    sessions, inventory, identity, _ = world
    entry = await make_allowlist_entry(inventory.staging.id, "uptime", inventory.admin)
    plan = plan_of([inventory.staging], await classified_step(1, "uptime", (), None, True))

    async with sessions() as db:
        await proposals.record(db, identity, SPEC, {}, plan, {(1, inventory.staging.id): entry}, SOURCE)

    [row] = await tool_calls()
    assert (row.state, row.risk_class) == ("pending", "server_read")
    assert await approvals() == []
    assert await events("approval.requested") == []


async def test_a_record_whose_event_fails_leaves_no_tool_call_and_no_approval(world, monkeypatch):
    sessions, inventory, identity, _ = world

    async def busy(db, event):
        raise AuditChainBusy("the audit chain stayed locked")

    monkeypatch.setattr("app.gateway.proposals.record_event", busy)
    plan = plan_of([inventory.staging], await classified_step(1, "uptime", (), None, True))

    async with sessions() as db:
        with pytest.raises(AuditChainBusy):
            await proposals.record(db, identity, SPEC, {}, plan, {}, SOURCE)

    assert await tool_calls() == []
    assert await approvals() == []
    async with owner_session() as session:
        assert (await session.execute(text("SELECT count(*) FROM audit_log"))).scalar() == 0


# A blocked call


async def test_a_blocked_call_is_recorded_with_its_group_and_answers_blocked(world):
    sessions, inventory, identity, second = world
    blocked = Blocked("secret_not_allowed", secret="db_pass", server=second)
    outcome = proposals.blocked_outcome(SPEC.name, blocked)

    async with sessions() as db:
        tool_call_id = await proposals.record_outcome(
            db, identity, SPEC.name, SENT, RiskClass.DESTRUCTIVE, outcome, inventory.staging.server_group_id, SOURCE
        )

    assert (outcome.answer.ok, outcome.answer.body) == (
        False,
        {"outcome": "blocked", "reason": "secret_not_allowed", "secret": "db_pass", "server": "web-2"},
    )
    [row] = await tool_calls()
    assert (row.id, row.state, row.detail, row.risk_class, row.arguments) == (
        tool_call_id,
        "blocked",
        "secret_not_allowed",
        "destructive",
        SENT,
    )
    assert row.finished_at is not None
    [event] = await events("tool_call.blocked")
    assert event.context["server_group_id"] == str(inventory.staging.server_group_id)
    assert (event.target_type, event.target_id) == ("server", str(second.id))
    assert event.result_detail == {
        "tool": "run_command",
        "reason": "secret_not_allowed",
        "secret": "db_pass",
        "server_id": str(second.id),
    }


async def test_a_forbidden_call_is_blocked_with_its_rule_and_no_single_server(world):
    sessions, inventory, identity, _ = world
    outcome = proposals.blocked_outcome(SPEC.name, Blocked("forbidden", rule="rm_root"))

    async with sessions() as db:
        await proposals.record_outcome(
            db, identity, SPEC.name, SENT, RiskClass.FORBIDDEN, outcome, inventory.staging.server_group_id, SOURCE
        )

    assert outcome.answer.body == {"outcome": "blocked", "reason": "forbidden", "rule": "rm_root", "server": None}
    [row] = await tool_calls()
    assert (row.state, row.risk_class) == ("blocked", "forbidden")
    [event] = await events("tool_call.blocked")
    assert event.target_type is None
    assert event.context["server_group_id"] == str(inventory.staging.server_group_id)
    assert event.result_detail == {"tool": "run_command", "reason": "forbidden", "rule": "rm_root", "server_id": None}
