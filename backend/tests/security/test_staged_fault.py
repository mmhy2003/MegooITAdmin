"""The staged fault on the fake server: the runaway process holds its file, so deleting the file frees nothing while it
runs, and leaving staged() ends it and deletes the file whatever happened. Then Phase 4's exit (PRD §16): the fault
fires a real alert, the agent finds its cause from the tools' answers, the group's Admin approves each command, the
alert resolves, and an Auditor follows the incident from the alert to the last execution."""

import asyncio
import json
import time
from datetime import UTC, datetime
from uuid import UUID

import pytest
from agents_helpers import make_profile
from alerts_helpers import alerts_of, make_rule
from auth_helpers import add_grant, signed_in
from collector_helpers import collecting, eventually, metric_rows, pinned_server
from conftest import owner_session
from gateway_helpers import TEST_KEY, gateway_with_executor
from incident import FIND, incident_policy, staged
from model_stub import ModelStub, chat_seen
from sqlalchemy import func, select, update
from staged_fault import SplitDoor, chat_incident_policy
from vault_door_helpers import vault_app

from app.agents.models import ToolCall
from app.agents.prompt import evidence_block, wrap
from app.agents.worker.runner import Runner
from app.alerts.models import Alert
from app.approvals.models import Approval, Execution
from app.core.config import get_settings
from app.gateway.classifier.classify import classify
from app.inventory.models import Server
from app.vault.door import use_door

pytestmark = pytest.mark.usefixtures("clean_alerts")

# The files the process holds open. Read as ops, its owner: the container's root lacks CAP_SYS_PTRACE, so it cannot
# read another account's descriptors. dash keeps the file on a saved descriptor while each sleep runs, so its number
# changes; one of them always holds it.
HELD = 'for fd in /proc/"$1"/fd/*; do readlink "$fd"; done'


def test_the_runaway_process_holds_the_disk_until_it_ends_and_its_file_goes(fake_server):
    with staged(fake_server, 64) as fault:
        def held() -> list[str]:
            return fake_server.exec("sh", "-c", HELD, "sh", str(fault.pid), user="ops").stdout.splitlines()

        assert fake_server.exec("stat", "-c", "%s", fault.path).stdout.strip() == str(64 * 1048576)
        assert fault.path in held()
        cmdline = fake_server.exec("cat", f"/proc/{fault.pid}/cmdline").stdout
        assert fault.path in cmdline.split("\0")

        assert fake_server.exec("rm", "-f", "--", fault.path).returncode == 0
        assert f"{fault.path} (deleted)" in held()

        assert fake_server.exec("kill", str(fault.pid)).returncode == 0
        # kill -0 fails once the process is gone; it may take a moment to end.
        gone = 'for _ in $(seq 50); do kill -0 "$1" 2>/dev/null || exit 0; sleep 0.1; done; exit 1'
        assert fake_server.exec("sh", "-c", gone, "sh", str(fault.pid)).returncode == 0

    assert fake_server.exec("test", "-e", fault.path).returncode != 0
    assert fake_server.exec("pgrep", "-f", "--", fault.path).stdout == ""


PATH = "/var/tmp/runaway-ab.bin"
LS = (
    "  131 292972 -rw-r--r--   1 ops ops 300000000 Dec 15 10:00 /var/log/big.log\n"
    f"  132 524288 -rw-r--r--   1 ops ops 536870912 Dec 15 10:01 {PATH}\n"
)
ROWS = [
    {"pid": 10, "user": "root", "cpu": 0.0, "memory": 1.0, "command": "/usr/sbin/sshd -D", "unit": None,
     "container": None},
    {"pid": 4242, "user": "ops", "cpu": 3.0, "memory": 0.2,
     "command": f"/bin/sh /usr/local/bin/runaway-writer {PATH} 512", "unit": None, "container": None},
]


def asked() -> list[dict]:
    piece = {"kind": "alert", "server": "web-01", "label": "Disk filling",
             "text": "Metric: disk.used_percent\nInstance: /", "nonce": "e1"}
    return [{"role": "system", "content": "rules"},
            {"role": "user", "content": "web-01 is alerting: find out why and fix it.\n\n" + evidence_block(piece)}]


def replied(messages: list[dict], reply: dict, tool: str, answer) -> list[dict]:
    """The conversation after `reply` called `tool` and the tool answered `answer`."""
    [call] = reply["tool_calls"]
    assert call["name"] == tool
    return [*messages,
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"c{len(messages)}", "type": "function",
                 "function": {"name": tool, "arguments": json.dumps(call["arguments"])}}]},
            {"role": "tool", "tool_call_id": f"c{len(messages)}", "content": wrap(tool, f"n{len(messages)}", answer)}]


def found(output: str) -> dict:
    return {"outcome": "run", "failed_at": None, "steps": [
        {"step": 1, "command": FIND.format(mount="/"), "edited_by": None, "results": [
            {"server": "web-01", "exit_status": 0, "timed_out": False, "output": output, "truncated": False,
             "duration_ms": 40}]}]}


def listed(rows: list[dict]) -> dict:
    return {"outcome": "run", "server": "web-01", "processes": rows, "truncated": False}


def policy(messages: list[dict]) -> dict:
    return incident_policy(chat_seen({"messages": messages}))


def test_the_policy_reads_each_answer_before_its_next_proposal():
    messages = asked()
    first = policy(messages)
    [call] = first["tool_calls"]
    assert (call["name"], call["arguments"]["servers"]) == ("run_command", ["web-01"])
    assert call["arguments"]["command"] == FIND.format(mount="/")

    messages = replied(messages, first, "run_command", found(LS))
    second = policy(messages)
    [call] = second["tool_calls"]
    assert call["name"] == "list_processes"
    assert {k: call["arguments"][k] for k in ("server", "sort", "limit")} == {
        "server": "web-01", "sort": "memory", "limit": 200}

    messages = replied(messages, second, "list_processes", listed(ROWS))
    third = policy(messages)
    [call] = third["tool_calls"]
    assert (call["name"], call["arguments"]["servers"]) == ("run_command", ["web-01"])
    assert call["arguments"]["steps"] == ["sudo -n kill 4242", f"sudo -n rm -- {PATH}"]

    messages = replied(messages, third, "run_command", found(""))
    last = policy(messages)
    assert "tool_calls" not in last
    assert "4242" in last["text"] and PATH in last["text"]


def test_the_policy_says_so_when_a_step_finds_nothing():
    messages = asked()
    first = policy(messages)
    nothing = policy(replied(messages, first, "run_command", found("")))
    assert set(nothing) == {"text"}

    messages = replied(messages, first, "run_command", found(LS))
    second = policy(messages)
    nobody = policy(replied(messages, second, "list_processes", listed(ROWS[:1])))
    assert set(nobody) == {"text"}
    assert PATH in nobody["text"]


async def test_the_policys_commands_need_one_approval_each():
    assert (await classify(FIND.format(mount="/"), (), None)).risk_class == "server_read"
    for command in ("sudo -n kill 4242", f"sudo -n rm -- {PATH}"):
        assert (await classify(command, (), None)).risk_class == "change"


async def approve_each(turn: asyncio.Task, admin_client, timeout: float = 180) -> list[UUID]:
    """As the group's Admin, views and approves each proposal as it comes to wait, until the turn ends; returns the
    tool calls approved, in order."""
    approved: list[UUID] = []
    deadline = time.monotonic() + timeout
    while not turn.done():
        assert time.monotonic() < deadline, f"the turn did not end within {timeout} s"
        async with owner_session() as session:
            query = select(Approval.tool_call_id).where(Approval.state == "pending").order_by(Approval.created_at)
            waiting = list(dict.fromkeys((await session.scalars(query)).all()))
        for call in waiting:
            if call in approved:
                continue
            viewed = await admin_client.post(f"/api/proposals/{call}/viewed")
            assert viewed.status_code == 204, viewed.text
            answer = await admin_client.post(f"/api/proposals/{call}/approve", json={})
            assert answer.status_code == 200, answer.text
            approved.append(call)
        await asyncio.sleep(0.1)
    await turn
    return approved


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def child_nodes(node: dict) -> list[dict]:
    return [item["node"] for item in node["items"] if item["type"] == "node"]


async def disk_alert(server_id: UUID, rule_id: UUID) -> Alert | None:
    return next((a for a in await alerts_of(server_id) if a.rule_id == rule_id and a.instance == "/"), None)


async def test_the_agent_fixes_a_staged_fault_and_an_auditor_follows_it(
    api, clock, collector_sessions, worker_sessions, gateway_sessions, executor_sessions, executor, vault_door,
    fake_server, tmp_path,
):
    server = await pinned_server(fake_server, "web-01")
    async with owner_session() as session:
        settings_of = {"connection_settings": {"username": "megoo", "command_account": "megoo-run"}}
        await session.execute(update(Server).where(Server.id == server.id).values(settings_of))
        await session.commit()
    group = server.server_group_id
    use_door(SplitDoor(vault_app(executor_sessions)))

    async with (
        collecting(collector_sessions, tmp_path),
        ModelStub() as stub,
        gateway_with_executor(gateway_sessions, executor_sessions) as url,
        signed_in(api, clock, "olga@example.com") as (operator, operator_client),
        signed_in(api, clock, "adam@example.com") as (admin, admin_client),
    ):
        await add_grant(operator.id, group, "operator")
        await add_grant(admin.id, group, "admin")
        await eventually(lambda: metric_rows(server.id), timeout=30)

        # A rule that fires, at once, when / holds 256 MiB more than it does now.
        df = fake_server.exec("df", "-kP", "/").stdout.splitlines()[-1].split()
        used, avail = int(df[2]), int(df[3])
        rule = await make_rule(
            name="Disk filling", metric="disk.used_percent", comparison="above",
            threshold=(used + 262144) / (used + avail) * 100, duration_seconds=0, server_id=server.id,
        )
        await asyncio.sleep(3)
        moved = "an alert fired before the fault was staged: the host's disk moved"
        assert await disk_alert(server.id, rule.id) is None, moved

        before = fake_server.sign_ins(user="megoo-run")
        staged_at = datetime.now(UTC)
        with staged(fake_server) as fault:
            async def in_state(state: str) -> bool:
                alert = await disk_alert(server.id, rule.id)
                return alert is not None and alert.state == state

            await eventually(lambda: in_state("firing"), timeout=60)
            alert = await disk_alert(server.id, rule.id)
            profile_id = await make_profile("Ops", api_base=stub.url, key="sk-stub")
            started = await operator_client.post(
                "/api/agent-sessions",
                json={"agent_profile_id": str(profile_id), "message": "web-01 is alerting: find out why and fix it.",
                      "evidence": [{"kind": "alert", "alert_id": str(alert.id)}]},
            )
            session_id = UUID(ok(started)["id"])
            stub.policy = chat_incident_policy
            settings = get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})
            turn = asyncio.create_task(Runner(worker_sessions, settings).run_turn(session_id))
            calls = await approve_each(turn, admin_client)

            await eventually(lambda: in_state("resolved"), timeout=60)
            assert fake_server.exec("kill", "-0", str(fault.pid)).returncode != 0
            assert fake_server.exec("test", "-e", fault.path).returncode != 0

    # Each command the agent ran shows the Admin's approval of that very command, and nothing ran on an allowlist.
    async with owner_session() as session:
        tools = {c.id: c.tool for c in await session.scalars(select(ToolCall).where(ToolCall.id.in_(calls)))}
        ran = (await session.execute(
            select(Execution, Approval).join(Approval, Execution.approval_id == Approval.id)
            .where(Execution.tool_call_id.in_(calls)).order_by(Execution.started_at)
        )).all()
        executions = await session.scalar(select(func.count()).select_from(Execution).where(
            Execution.tool_call_id.in_(calls)))
        approvals = await session.scalar(select(func.count()).select_from(Approval).where(
            Approval.tool_call_id.in_(calls)))
        alert = await session.get(Alert, alert.id)
    assert len(calls) == 3
    assert [tools[c] for c in calls] == ["run_command", "list_processes", "run_command"]
    assert (executions, len(ran), approvals) == (4, 4, 4)
    for execution, approval in ran:
        assert execution.allowlist_id is None
        assert (approval.state, approval.approver_id) == ("approved", admin.id)
        assert approval.command == execution.command
    fix = [execution.command for execution, _ in ran if execution.tool_call_id == calls[2]]
    assert fix == [f"sudo -n kill {fault.pid}", f"sudo -n rm -- {fault.path}"]
    assert fake_server.sign_ins(user="megoo-run") - before == 4
    assert alert.fired_at > staged_at
    assert alert.state == "resolved"

    # An Auditor follows the incident from the last execution back up to the alert, and reads each proposal's story.
    async with signed_in(api, clock, "audrey@example.com", "auditor") as (_, auditor):
        found = ok(await auditor.get("/api/audit/events", params={"action": "execution.finished", "range": "1h"}))
        last = max(found["items"], key=lambda item: item["seq"])
        chain = ok(await auditor.get("/api/audit/chain", params={"event": last["seq"]}))
        summaries = ok(await auditor.get("/api/audit/approvals", params={"range": "1h"}))
        stories = [ok(await auditor.get(f"/api/audit/approvals/{call}")) for call in calls]

    root = chain["root"]
    assert (root["kind"], root["id"]) == ("alert", str(alert.id))
    lines = [item["event"]["action"] for item in root["items"] if item["type"] == "event"]
    assert {"alert.fired", "alert.resolved"} <= set(lines)
    [session_node] = child_nodes(root)
    assert (session_node["kind"], session_node["id"]) == ("agent_session", str(session_id))
    proposals = child_nodes(session_node)
    assert [(node["kind"], node["id"], node["status"]) for node in proposals] == [
        ("proposal", str(call), "ran") for call in calls]
    assert [len(child_nodes(node)) for node in proposals] == [1, 1, 2]
    assert {child["kind"] for node in proposals for child in child_nodes(node)} == {"execution"}

    assert sorted(item["id"] for item in summaries["items"]) == sorted(str(call) for call in calls)
    for item in summaries["items"]:
        assert item["outcome"] == "ran"
        assert "adam" in item["decided_by"]
    for story in stories:
        assert "approval.granted" in [event["action"] for event in story["events"]]
