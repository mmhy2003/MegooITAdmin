import re
from uuid import uuid4

import pytest
from approvals_helpers import as_role, insert_execution, make_allowlist_entry
from audit_helpers import put_event
from auth_helpers import make_group, make_server, signed_in
from sqlalchemy import text

from app.audit import Actor, Target, writer
from app.core.db import SessionLocal

ROUTE = "/api/audit/events"
AUDITOR = "audrey@example.com"
OPERATOR = "otto@example.com"
EVENT_KEYS = {"seq", "time", "actor", "on_behalf_of", "action", "category", "target", "context", "source"} | {
    "reason", "change", "result", "result_detail", "risk_class", "hash", "prev_hash"
}
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


async def test_an_auditor_reads_every_field_of_an_event_and_pages_at_the_limit(api, clock):
    for name in ("web-01", "web-02", "web-03"):
        await put_event(target=Target(type="server", id=str(uuid4()), name=name))
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        first = ok(await client.get(ROUTE, params={"action": "server.changed", "limit": 2}))
        params = {"action": "server.changed", "limit": 2, "before": first["next_before"]}
        second = ok(await client.get(ROUTE, params=params))

    assert [e["target"]["name"] for e in first["items"]] == ["web-03", "web-02"]
    assert [e["target"]["name"] for e in second["items"]] == ["web-01"]
    assert second["next_before"] is None
    event = first["items"][0]
    assert set(event) == EVENT_KEYS
    assert set(event["actor"]) == {"type", "id", "name", "details"}
    assert (event["actor"]["type"], event["actor"]["name"]) == ("human", "Alice")
    assert set(event["target"]) == {"type", "id", "name"}
    assert set(event["source"]) == {"ip", "user_agent", "auth_method", "mfa"}
    assert event["category"] == "inventory"
    assert HEX64.match(event["hash"]) and HEX64.match(event["prev_hash"])
    assert first["items"][1]["hash"] == event["prev_hash"]


async def test_the_answer_holds_the_readers_own_search_only_from_the_next_read_on(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (auditor, client):
        before = ok(await client.get(ROUTE, params={"action": "audit.searched"}))
        after = ok(await client.get(ROUTE, params={"action": "audit.searched"}))

    assert before["items"] == []
    [searched] = after["items"]
    assert searched["actor"]["id"] == str(auditor.id)
    assert searched["category"] == "audit"
    assert searched["result_detail"]["kind"] == "events"
    assert searched["result_detail"]["filters"] == {"range": "7d", "action": "audit.searched"}
    assert searched["result_detail"]["rows"] == 0
    assert searched["source"]["ip"] == "127.0.0.1"


async def test_an_operator_reads_only_their_own_activity(api, clock):
    await put_event(target=Target(type="server", id=str(uuid4()), name="db-01"))
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        items = ok(await client.get(ROUTE))["items"]

    assert items, "the operator's own sign-in is there"
    assert all(e["actor"]["id"] == str(otto.id) for e in items)


async def test_a_hidden_event_answers_like_a_missing_one(api, clock):
    hidden = await put_event()
    async with signed_in(api, clock, OPERATOR) as (_, client):
        for path in (f"{ROUTE}/{hidden.seq}", f"{ROUTE}/{hidden.seq + 10_000}"):
            for suffix in ("", "/output"):
                response = await client.get(path + suffix)
                assert (response.status_code, response.json()) == (404, {"detail": "not_found"}), path + suffix


async def test_one_event_reads_with_every_field(api, clock):
    event = await put_event(reason="disk is full", context={"server_id": str(uuid4())})
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        body = ok(await client.get(f"{ROUTE}/{event.seq}"))

    assert set(body) == EVENT_KEYS
    assert (body["seq"], body["reason"], body["context"]) == (event.seq, "disk is full", event.context)
    assert body["hash"] == event.hash.hex()


async def test_the_output_of_an_execution_event_is_its_execution_row(api, clock):
    web = await make_server((await make_group("production")).id, "web-01")
    async with signed_in(api, clock, AUDITOR, "auditor") as (auditor, client):
        entry = await make_allowlist_entry(web.id, "df -h", auditor.id)
        execution_id = await insert_execution(server_id=web.id, command="df -h", allowlist_id=entry)
        await as_role(
            "UPDATE executions SET finished_at = now(), exit_status = 3, timed_out = false, output = 'disk full',"
            " output_bytes = 9, truncated = true, duration_ms = 12, shell = 'bash' WHERE id = :id",
            {"id": execution_id},
        )
        finished = await put_event(
            actor=Actor.system("executor"), action="execution.finished", context={"execution_id": str(execution_id)}
        )
        orphan = await put_event(action="execution.finished", context={"execution_id": str(uuid4())})
        plain = await put_event()
        output = ok(await client.get(f"{ROUTE}/{finished.seq}/output"))
        without = await client.get(f"{ROUTE}/{plain.seq}/output")
        missing = await client.get(f"{ROUTE}/{orphan.seq}/output")

    assert output == {"output": "disk full", "truncated": True, "exit_status": 3}
    assert (without.status_code, without.json()) == (404, {"detail": "not_found"})
    assert (missing.status_code, missing.json()) == (404, {"detail": "not_found"})


async def test_a_limit_over_100_is_refused(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await client.get(ROUTE, params={"limit": 101})

    assert response.status_code == 422


async def test_a_busy_chain_answers_503_and_no_items(api, clock, monkeypatch):
    monkeypatch.setattr(writer, "LOCK_TIMEOUT", "100ms")
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        async with SessionLocal() as holder:
            await holder.execute(text("SELECT seq FROM audit_chain_head WHERE id = 1 FOR UPDATE"))
            try:
                response = await client.get(ROUTE, params={"q": "busy chain"})
            finally:
                await holder.rollback()

    assert (response.status_code, response.json()) == (503, {"detail": "audit_busy"})


@pytest.mark.parametrize("params", [{"category": "nope"}, {"range": "today"}, {"ip": "not-an-ip"}])
async def test_bad_filters_are_refused(api, clock, params):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await client.get(ROUTE, params=params)

    assert response.status_code == 422
