"""GET /api/audit/approvals: each proposal's story, folded from its events within the reader's scope."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from audit_helpers import put_event
from auth_helpers import events, signed_in

from app.audit import Actor, AuditEvent, Person, Result, Target

ROUTE = "/api/audit/approvals"
AUDITOR = "audrey@example.com"
OPERATOR = "otto@example.com"
GROUP = "96969696-0000-4000-8000-000000000009"
OUTCOMES = ("ran", "failed", "rejected", "expired", "waiting")
SUMMARY_KEYS = {"id", "requested_at", "profile", "model", "person", "servers", "first", "steps", "risk_class"} | {
    "outcome", "decided_by", "seconds_to_decision"
}


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


class _Proposals:
    """Records proposals of one agent session, each step one minute after the last when `start` is given."""

    def __init__(self, start: datetime | None = None, person: Person | None = None) -> None:
        self.session = str(uuid4())
        self.agent = Actor.agent(self.session, "Ops", "gpt-x")
        self.person = person or Person(id=str(uuid4()), name="Bob")
        self.time = start
        self.ids: dict[str, str] = {}

    async def put(self, action: str, call: str | None, actor: Actor | None = None, **fields) -> AuditEvent:
        actor = actor or self.agent
        if actor.type.value == "agent":
            fields.setdefault("on_behalf_of", self.person)
        context = {"agent_session_id": self.session, "server_group_id": GROUP}
        if call is not None:
            context["tool_call_id"] = call
        fields.setdefault("context", context)
        time = None
        if self.time is not None:
            self.time += timedelta(minutes=1)
            time = self.time
        return await put_event(action=action, actor=actor, time=time, **fields)

    async def propose(self, outcome: str, command: str) -> str:
        """One proposal that ends with `outcome`, then a line of the agent after it."""
        call = str(uuid4())
        self.ids[outcome] = call
        web = Target(type="server", id=str(uuid4()), name="web-01")
        steps = [
            {"step": 1, "kind": "command", "command": command, "servers": ["web-01"]},
            {"step": 2, "kind": "command", "command": "df -h", "servers": ["web-02"]},
        ]
        detail = {"tool": "run_command", "steps": steps, "reason": f"Because {outcome}", "expected_effect": "Space",
                  "undo": "Nothing"}
        await self.put("approval.requested", call, target=web, result_detail=detail, risk_class="change")
        decider = Actor.human(9, "Carol")
        proposal = Target(type="proposal", id=call)
        if outcome in ("ran", "failed"):
            await self.put("approval.granted", call, decider, target=proposal)
            failed_at = {"step": 1, "server": "web-01"} if outcome == "failed" else None
            await self.put("tool_call.run", call, target=web, result_detail={"failed_at": failed_at})
        elif outcome == "rejected":
            await self.put("approval.rejected", call, decider, target=proposal)
            await self.put("tool_call.rejected", call, target=web, result=Result.FAILURE)
        elif outcome == "expired":
            context = {"tool_call_id": call, "server_group_id": GROUP}
            await self.put("approval.expired", call, Actor.system("approvals"), target=proposal, context=context)
        await self.put("agent_message.sent", None, target=Target(type="agent_session", id=self.session))
        return call


async def seed_five(start: datetime | None = None, person: Person | None = None) -> _Proposals:
    proposals = _Proposals(start, person)
    for outcome in OUTCOMES:
        await proposals.propose(outcome, f"echo {outcome}")
    return proposals


async def test_each_outcome_filters_its_proposal_alone(api, clock):
    proposals = await seed_five()
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        every = ok(await client.get(ROUTE))
        alone = {outcome: ok(await client.get(ROUTE, params={"outcome": outcome})) for outcome in OUTCOMES}

    assert [s["outcome"] for s in every["items"]] == list(reversed(OUTCOMES))
    for outcome in OUTCOMES:
        assert [(s["id"], s["outcome"]) for s in alone[outcome]["items"]] == [(proposals.ids[outcome], outcome)]


async def test_the_summary_of_a_proposal(api, clock):
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=1)
    proposals = await seed_five(start)
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        page = ok(await client.get(ROUTE, params={"outcome": "ran"}))

    [summary] = page["items"]
    assert set(summary) == SUMMARY_KEYS
    assert page["next_before"] is None
    assert summary["id"] == proposals.ids["ran"]
    assert datetime.fromisoformat(summary["requested_at"]) == start + timedelta(minutes=1)
    assert (summary["profile"], summary["model"]) == ("Ops", "gpt-x")
    assert summary["person"] == {"id": proposals.person.id, "name": "Bob"}
    assert summary["servers"] == ["web-01", "web-02"]
    assert (summary["first"], summary["steps"], summary["risk_class"]) == ("echo ran", 2, "change")
    assert summary["decided_by"] == ["Carol"]
    assert summary["seconds_to_decision"] == 60


async def test_the_list_pages_at_the_limit(api, clock):
    await seed_five()
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        first = ok(await client.get(ROUTE, params={"limit": 3}))
        second = ok(await client.get(ROUTE, params={"limit": 3, "before": first["next_before"]}))

    assert [s["outcome"] for s in first["items"]] == ["waiting", "expired", "rejected"]
    assert [s["outcome"] for s in second["items"]] == ["failed", "ran"]
    assert second["next_before"] is None


async def test_the_story_of_a_proposal(api, clock):
    proposals = await seed_five()
    call = proposals.ids["ran"]
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        story = ok(await client.get(f"{ROUTE}/{call}"))
        waiting = ok(await client.get(f"{ROUTE}/{proposals.ids['waiting']}"))

    assert set(story) == SUMMARY_KEYS | {"reason", "expected_effect", "undo", "events", "next"}
    assert (story["id"], story["outcome"]) == (call, "ran")
    assert (story["reason"], story["expected_effect"], story["undo"]) == ("Because ran", "Space", "Nothing")
    assert [e["action"] for e in story["events"]] == ["approval.requested", "approval.granted", "tool_call.run"]
    assert all(e["context"]["tool_call_id"] == call for e in story["events"])
    assert story["next"]["action"] == "agent_message.sent"
    assert story["next"]["seq"] == story["events"][-1]["seq"] + 1
    # The waiting proposal has not ended: nothing comes after it yet.
    assert (waiting["outcome"], waiting["next"]) == ("waiting", None)


async def test_an_operator_sees_only_the_proposals_made_for_them(api, clock):
    await seed_five()
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        mine = await seed_five(person=Person(id=str(otto.id), name="otto"))
        items = ok(await client.get(ROUTE))["items"]
        expired = ok(await client.get(ROUTE, params={"outcome": "expired"}))["items"]

    assert sorted(s["id"] for s in items) == sorted(mine.ids.values())
    assert all(s["person"]["id"] == str(otto.id) for s in items)
    # The expiry is the system's, not done for the person: out of their scope, so the proposal still waits for them.
    assert expired == []
    assert {s["id"]: s["outcome"] for s in items}[mine.ids["expired"]] == "waiting"


async def test_a_hidden_proposal_answers_like_a_missing_one(api, clock):
    hidden = await seed_five()
    async with signed_in(api, clock, OPERATOR) as (_, client):
        for call in (hidden.ids["ran"], str(uuid4())):
            response = await client.get(f"{ROUTE}/{call}")
            assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_listing_proposals_is_recorded_as_a_search_with_its_outcome(api, clock):
    await seed_five()
    async with signed_in(api, clock, AUDITOR, "auditor") as (audrey, client):
        for _ in range(2):
            ok(await client.get(ROUTE, params={"outcome": "rejected", "q": "echo"}))

    [searched] = await events("audit.searched")
    assert searched.actor_id == str(audrey.id)
    detail = searched.result_detail
    assert (detail["kind"], detail["filters"], detail["q"], detail["rows"]) == (
        "approvals",
        {"range": "7d", "outcome": "rejected"},
        "echo",
        1,
    )


async def test_opening_a_story_records_nothing(api, clock):
    proposals = await seed_five()
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        ok(await client.get(f"{ROUTE}/{proposals.ids['ran']}"))

    assert await events("audit.searched") == []


async def test_an_unknown_outcome_is_refused(api, clock):
    async with signed_in(api, clock, AUDITOR, "auditor") as (_, client):
        response = await client.get(ROUTE, params={"outcome": "blocked"})

    assert response.status_code == 422
