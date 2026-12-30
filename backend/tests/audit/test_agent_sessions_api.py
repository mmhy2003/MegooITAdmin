"""GET /api/audit/agent-sessions: Owners and Auditors list every person's agent sessions, newest first, with the tokens
and the cost of each. Nobody else may, and each new search is recorded."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from agents_helpers import make_write_up
from auth_helpers import add_grant, events, make_group, make_user, signed_in
from conftest import owner_session

from app.agents.models import AgentMessage, AgentSession

ROUTE = "/api/audit/agent-sessions"
AT = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


async def make_session(user_id, started_at: datetime, *, title: str = "probe", ended: bool = False) -> UUID:
    """Inserts a session of the person as the owner, as start would write it."""
    async with owner_session() as session:
        found = AgentSession(
            id=uuid4(),
            user_id=user_id,
            profile_name="disk-doctor",
            backend="litellm",
            model="openai/megoo-stub",
            title=title,
            started_at=started_at,
            ended_at=started_at + timedelta(minutes=5) if ended else None,
        )
        session.add(found)
        await session.commit()
        return found.id


async def add_reply(session_id: UUID, **usage) -> None:
    """Inserts an assistant row with its usage, as the worker would write it."""
    async with owner_session() as session:
        session.add(AgentMessage(session_id=session_id, role="assistant", content={"text": "ok"}, **usage))
        await session.commit()


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def at(time: datetime) -> str:
    return time.isoformat().replace("+00:00", "Z")


async def test_an_auditor_lists_two_persons_sessions_with_their_tokens_and_cost(api, clock):
    alice, _ = await make_user(email="alice@example.com", name="Alice", platform_role=None)
    bob, _ = await make_user(email="bob@example.com", name="Bob", platform_role=None)
    older = await make_session(alice.id, AT, title="disk full", ended=True)
    await add_reply(older, input_tokens=100, output_tokens=20, cost_microusd=1500)
    await add_reply(older, input_tokens=50, output_tokens=5, cost_microusd=None)
    newer = await make_session(bob.id, AT + timedelta(hours=1), title="slow web")
    await add_reply(newer, input_tokens=7, output_tokens=None)

    async with signed_in(api, clock, "auditor@example.com", "auditor") as (_, client):
        body = ok(await client.get(ROUTE))

    assert body["next_before"] is None
    assert body["items"] == [
        {
            "id": str(newer),
            "person": {"id": str(bob.id), "name": "Bob"},
            "profile": "disk-doctor",
            "model": "openai/megoo-stub",
            "title": "slow web",
            "started_at": at(AT + timedelta(hours=1)),
            "ended_at": None,
            "input_tokens": 7,
            "output_tokens": 0,
            "cost_microusd": None,
        },
        {
            "id": str(older),
            "person": {"id": str(alice.id), "name": "Alice"},
            "profile": "disk-doctor",
            "model": "openai/megoo-stub",
            "title": "disk full",
            "started_at": at(AT),
            "ended_at": at(AT + timedelta(minutes=5)),
            "input_tokens": 150,
            "output_tokens": 25,
            "cost_microusd": 1500,
        },
    ]


async def test_a_session_without_messages_counts_nothing(api, clock):
    alice, _ = await make_user(email="alice@example.com", name="Alice", platform_role=None)
    await make_session(alice.id, AT)

    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        [item] = ok(await client.get(ROUTE))["items"]

    assert (item["input_tokens"], item["output_tokens"], item["cost_microusd"]) == (0, 0, None)


async def test_messages_and_write_ups_are_each_counted_once(api, clock):
    alice, _ = await make_user(email="alice@example.com", name="Alice", platform_role=None)
    both = await make_session(alice.id, AT + timedelta(hours=1))
    await add_reply(both, input_tokens=100, output_tokens=20, cost_microusd=1500)
    await add_reply(both, input_tokens=50, output_tokens=5, cost_microusd=None)
    await make_write_up(both, "failed", input_tokens=7, output_tokens=2, cost_microusd=30)
    await make_write_up(both, "done", 2, input_tokens=3, output_tokens=1)
    only_a_write_up = await make_session(alice.id, AT)
    await make_write_up(only_a_write_up, "done", input_tokens=4, output_tokens=6, cost_microusd=8)

    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        items = ok(await client.get(ROUTE))["items"]

    assert [(i["id"], i["input_tokens"], i["output_tokens"], i["cost_microusd"]) for i in items] == [
        (str(both), 160, 28, 1530),
        (str(only_a_write_up), 4, 6, 8),
    ]


async def test_an_operator_gets_403_and_it_is_recorded(api, clock):
    group = await make_group("staging")
    async with signed_in(api, clock, "operator@example.com") as (operator, client):
        await add_grant(operator.id, group.id, "operator")
        response = await client.get(ROUTE)

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    [denied] = await events("access.denied")
    assert (denied.actor_id, denied.result_detail) == (
        str(operator.id),
        {"required": "owner_or_auditor", "route": f"GET {ROUTE}"},
    )
    assert await events("audit.searched") == []


async def test_the_list_pages_newest_first_under_equal_times(api, clock):
    alice, _ = await make_user(email="alice@example.com", name="Alice", platform_role=None)
    ids = {await make_session(alice.id, AT + timedelta(minutes=minute // 2)) for minute in range(51)}

    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        first = ok(await client.get(ROUTE))
        second = ok(await client.get(ROUTE, params={"before": first["next_before"]}))
        bad = await client.get(ROUTE, params={"before": "not a cursor"})

    assert (len(first["items"]), len(second["items"]), second["next_before"]) == (50, 1, None)
    listed = first["items"] + second["items"]
    assert {item["id"] for item in listed} == {str(i) for i in ids}
    keys = [(item["started_at"], item["id"]) for item in listed]
    assert keys == sorted(keys, reverse=True)
    assert (bad.status_code, bad.json()) == (422, {"detail": "bad_cursor"})


async def test_listing_is_recorded_once_per_search(api, clock):
    alice, _ = await make_user(email="alice@example.com", name="Alice", platform_role=None)
    await make_session(alice.id, AT)
    await make_session(alice.id, AT + timedelta(hours=1))

    async with signed_in(api, clock, "auditor@example.com", "auditor") as (audrey, client):
        for _ in range(2):
            ok(await client.get(ROUTE))

    [searched] = await events("audit.searched")
    assert searched.actor_id == str(audrey.id)
    detail = searched.result_detail
    assert (detail["kind"], detail["filters"], detail["q"], detail["rows"]) == ("agent_sessions", {}, None, 2)
