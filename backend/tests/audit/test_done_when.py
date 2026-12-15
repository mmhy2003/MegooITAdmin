"""MITA-51's done-when: a staged incident recorded for real, end to end. The collector fires an alert on web-01, an
Owner sends it to the assistant as evidence, the agent proposes a command there, another Owner views, edits and
approves it, and it runs. An Auditor then follows the chain from the execution back up to the alert, and reads the
proposal's story on the Approvals view."""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from agents_helpers import ASKED, make_profile, pending
from alerts_helpers import make_alert
from auth_helpers import signed_in
from conftest import owner_session
from gateway_helpers import TEST_KEY, fake_server_in, gateway_with_executor, make_inventory
from model_stub import ModelStub
from vault_door_helpers import AGENT_TOKEN, BACKEND_TOKEN, caller_door, vault_app

from app.agents.worker.runner import Runner
from app.alerts.actions import alert_event
from app.audit import record
from app.collector.alerts.engine import Firing, ServerInfo, Transition
from app.core.config import get_settings
from app.vault.door import use_door

pytestmark = pytest.mark.usefixtures("clean_alerts")

AUDITOR = "audrey@example.com"


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


async def fire(server) -> uuid.UUID:
    """An alert on the server, its row and its alert.fired event, as the collector writes them."""
    fired_at = datetime.now(UTC)
    alert = await make_alert(server.id, fired_at=fired_at)
    firing = Firing(
        alert_id=alert.id,
        rule_id=None,
        server_id=server.id,
        instance=alert.instance,
        snapshot=(alert.metric, alert.comparison, alert.threshold, alert.duration_seconds, alert.severity),
        rule_name=alert.rule_name,
        fired_at=fired_at,
        value=alert.value,
        last_value=alert.last_value,
        peak_value=alert.peak_value,
    )
    transition = Transition(
        kind="fired",
        alert_id=alert.id,
        server=ServerInfo(id=server.id, group_id=server.server_group_id, name=server.name),
        instance=alert.instance,
        at=fired_at,
        rule=None,
        firing=firing,
    )
    async with owner_session() as session:
        await record(session, alert_event(transition))
        await session.commit()
    return alert.id


def child_nodes(node: dict) -> list[dict]:
    return [item["node"] for item in node["items"] if item["type"] == "node"]


async def test_an_auditor_follows_a_staged_incident_from_the_alert_to_the_execution(
    api, clock, worker_sessions, gateway_sessions, executor_sessions, executor, fake_server
):
    app = vault_app(executor_sessions)
    use_door(caller_door(app, BACKEND_TOKEN))
    inventory = await make_inventory()
    web = await fake_server_in(fake_server, inventory.staging.server_group_id, "web-01")
    alert_id = await fire(web)
    proposal = {"servers": ["web-01"], "command": "uptime", **ASKED}

    async with (
        ModelStub() as stub,
        gateway_with_executor(gateway_sessions, executor_sessions) as url,
        signed_in(api, clock, "starter@example.com", "owner") as (_, starter),
        signed_in(api, clock, "decider@example.com", "owner") as (_, decider),
    ):
        profile_id = await make_profile("Ops", api_base=stub.url, key="sk-stub")

        # 1. The Owner sends the alert to the assistant as evidence.
        started = await starter.post(
            "/api/agent-sessions",
            json={"agent_profile_id": str(profile_id), "message": "Why is web-01 alerting?",
                  "evidence": [{"kind": "alert", "alert_id": str(alert_id)}]},
        )
        session_id = uuid.UUID(ok(started)["id"])

        # 2. The agent proposes uptime on web-01; another Owner views it, edits the command and approves it.
        stub.script = [
            {"tool_calls": [{"name": "run_command", "arguments": proposal}]},
            {"text": "web-01 has been up for a while."},
        ]
        settings = get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})
        use_door(caller_door(app, AGENT_TOKEN))
        try:
            turn = asyncio.create_task(Runner(worker_sessions, settings).run_turn(session_id))
            waiting = await pending()
            call = waiting.tool_call_id
            viewed = await decider.post(f"/api/proposals/{call}/viewed")
            assert viewed.status_code == 204, viewed.text
            ok(await decider.post(f"/api/proposals/{call}/steps/1/command", json={"command": "uptime -p"}))
            ok(await decider.post(f"/api/proposals/{call}/approve", json={}))
            await asyncio.wait_for(turn, 60)
        finally:
            use_door(caller_door(app, BACKEND_TOKEN))

    # 3. An Auditor starts from the execution and follows the chain up to the alert.
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, auditor):
        found = ok(await auditor.get("/api/audit/events", params={"action": "execution.finished", "range": "1h"}))
        [finished] = found["items"]
        chain = ok(await auditor.get("/api/audit/chain", params={"event": finished["seq"]}))
        approvals = ok(await auditor.get("/api/audit/approvals", params={"range": "1h"}))
        story = ok(await auditor.get(f"/api/audit/approvals/{call}"))

    root = chain["root"]
    assert (root["kind"], root["id"]) == ("alert", str(alert_id))
    [session_node] = child_nodes(root)
    assert (session_node["kind"], session_node["id"]) == ("agent_session", str(session_id))
    [proposal_node] = child_nodes(session_node)
    assert (proposal_node["kind"], proposal_node["id"], proposal_node["status"]) == ("proposal", str(call), "ran")
    [execution_node] = child_nodes(proposal_node)
    assert execution_node["kind"] == "execution"
    assert finished["seq"] in [item["event"]["seq"] for item in execution_node["items"] if item["type"] == "event"]

    [summary] = approvals["items"]
    assert (summary["id"], summary["outcome"]) == (str(call), "ran")
    assert "decider" in summary["decided_by"]
    assert story["next"] is not None
    assert "approval.edited" in [event["action"] for event in story["events"]]
