"""GET /api/audit/chain: the staged night on web-01, recorded for real and read back as one tree within the reader's
scope."""

from datetime import datetime
from uuid import UUID

from audit_helpers import put_event
from auth_helpers import add_grant, events, make_group, signed_in
from test_tree import ALERT, E1, GROUP, SESSION, T1, T2, incident

from app.audit import Actor, AuditEvent, Target
from app.core.db import SessionLocal
from app.inventory.models import ServerGroup

ROUTE = "/api/audit/chain"
AUDITOR = "audrey@example.com"
ADMIN = "adam@example.com"


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


async def seed(**options) -> list[AuditEvent]:
    """Records the night of test_tree's incident, in order, and returns its rows."""
    return [await put_event(**fields) for fields in incident(**options).fields]


async def make_production() -> None:
    """The group the night's events name, so a reader can be its Admin."""
    async with SessionLocal() as session:
        session.add(ServerGroup(id=UUID(GROUP), name="production"))
        await session.commit()


def first(rows: list[AuditEvent], action: str, tool_call_id: str | None = None) -> AuditEvent:
    return next(
        e
        for e in rows
        if e.action == action and (tool_call_id is None or e.context.get("tool_call_id") == tool_call_id)
    )


def shape(node: dict) -> tuple:
    """A node as (kind, id, [its items]), an event line as its action."""
    items = [shape(item["node"]) if item["type"] == "node" else item["event"]["action"] for item in node["items"]]
    return node["kind"], node["id"], items


def seqs(node: dict) -> list[int]:
    found: list[int] = []
    for item in node["items"]:
        found.extend(seqs(item["node"]) if item["type"] == "node" else [item["event"]["seq"]])
    return found


async def test_an_auditor_follows_the_execution_up_to_the_alert(api, clock):
    rows = await seed()
    finished = first(rows, "execution.finished")
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        chain = ok(await client.get(ROUTE, params={"event": finished.seq}))

    root = chain["root"]
    assert (root["kind"], root["id"], root["title"], root["status"]) == ("alert", ALERT, "Disk almost full", "resolved")
    assert shape(root) == (
        "alert",
        ALERT,
        [
            "alert.fired",
            (
                "agent_session",
                SESSION,
                [
                    "agent_session.started",
                    "agent_message.sent",
                    (
                        "proposal",
                        T1,
                        [
                            "approval.requested",
                            "approval.viewed",
                            "approval.edited",
                            "approval.granted",
                            "tool_call.run",
                            ("execution", E1, ["execution.started", "execution.finished"]),
                        ],
                    ),
                    ("proposal", T2, ["approval.requested", "approval.rejected", "tool_call.rejected"]),
                    "tool_call.run",
                ],
            ),
            "alert.resolved",
        ],
    )
    assert chain["count"] == len(rows)
    assert sorted(seqs(root)) == [e.seq for e in rows]
    assert chain["truncated"] is False
    times = (datetime.fromisoformat(chain["first_time"]), datetime.fromisoformat(chain["last_time"]))
    assert times == (rows[0].time, rows[-1].time)
    line = root["items"][0]["event"]
    assert (line["seq"], line["category"], len(line["hash"])) == (rows[0].seq, "monitoring", 64)


async def test_a_tool_call_event_without_its_session_finds_the_session_then_the_alert(api, clock):
    rows = await seed()
    expired = await put_event(
        action="approval.expired",
        actor=Actor.system("approvals"),
        target=Target(type="proposal", id=T2),
        context={"tool_call_id": T2},
    )
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        chain = ok(await client.get(ROUTE, params={"event": expired.seq}))

    assert (chain["root"]["kind"], chain["root"]["id"]) == ("alert", ALERT)
    assert chain["count"] == len(rows) + 1
    assert expired.seq in seqs(chain["root"])


async def test_a_remote_session_event_gathers_the_events_of_its_session(api, clock):
    started = await put_event(action="remote_session.started", context={"remote_session": "r-1"})
    ended = await put_event(action="remote_session.ended", context={"remote_session": "r-1"})
    await put_event(action="remote_session.started", context={"remote_session": "r-2"})
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        chain = ok(await client.get(ROUTE, params={"event": ended.seq}))

    assert (chain["root"]["kind"], chain["root"]["id"]) == ("remote_session", "r-1")
    assert seqs(chain["root"]) == [started.seq, ended.seq]


async def test_an_admin_of_another_group_cannot_start_from_the_night(api, clock):
    rows = await seed()
    other = await make_group("staging")
    async with signed_in(api, clock, ADMIN) as (adam, client):
        await add_grant(adam.id, other.id, "admin")
        response = await client.get(ROUTE, params={"event": first(rows, "execution.finished").seq})

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_an_admin_of_the_group_sees_the_tree_without_the_persons_own_events(api, clock):
    await make_production()
    rows = await seed()
    async with signed_in(api, clock, ADMIN) as (adam, client):
        await add_grant(adam.id, UUID(GROUP), "admin")
        chain = ok(await client.get(ROUTE, params={"event": first(rows, "execution.finished").seq}))

    # Bob's start of the session and the agent's message carry no group: with the alert out of reach, the session
    # is the top of what the Admin sees.
    root = chain["root"]
    assert (root["kind"], root["id"], root["title"]) == ("agent_session", SESSION, "agent_session 5e5e5e5e")
    in_group = [e.seq for e in rows if e.context.get("tool_call_id")]
    assert sorted(seqs(root)) == in_group
    assert chain["count"] == len(in_group)
    hidden = {first(rows, "agent_session.started").seq, first(rows, "agent_message.sent").seq}
    assert not hidden & set(seqs(root))


async def test_an_event_without_chain_ids_has_no_chain(api, clock):
    lone = await put_event()
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        chain = ok(await client.get(ROUTE, params={"event": lone.seq}))

    assert chain == {"root": None, "count": 0, "first_time": None, "last_time": None, "truncated": False}


async def test_reading_a_chain_is_recorded_as_a_search(api, clock):
    rows = await seed()
    start = first(rows, "approval.granted", T1)
    async with signed_in(api, clock, AUDITOR, "auditor") as (audrey, client):
        chain = ok(await client.get(ROUTE, params={"event": start.seq}))
        again = await client.get(ROUTE, params={"event": start.seq})

    assert again.status_code == 200
    [searched] = await events("audit.searched")
    assert searched.actor_id == str(audrey.id)
    detail = searched.result_detail
    assert (detail["kind"], detail["filters"], detail["q"], detail["rows"]) == (
        "chain",
        {"event": start.seq},
        None,
        chain["count"],
    )
