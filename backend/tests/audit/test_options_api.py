"""GET /api/audit/options: the filter pickers offer only the people, servers, groups, tags and actions the reader may
see, and reading them is not a search."""

from datetime import UTC, datetime, timedelta

from audit_helpers import put_event
from auth_helpers import add_grant, events, make_group, make_server, make_user, signed_in

from app.audit import Actor, Person, Target
from app.audit.catalog import CATEGORIES, OTHER, SYSTEM_COMPONENTS

ROUTE = "/api/audit/options"


def ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


async def two_groups():
    """Groups A and B, each with a server, and a person granted in each."""
    a, b = await make_group("group-a"), await make_group("group-b")
    web = await make_server(a.id, "web-01", tags=("prod", "web"))
    db = await make_server(b.id, "db-01", tags=("prod", "db"))
    ann, _ = await make_user(email="ann@example.com", name="Ann", platform_role=None)
    ben, _ = await make_user(email="ben@example.com", name="Ben", platform_role=None)
    await add_grant(ann.id, a.id, "operator")
    await add_grant(ben.id, b.id, "operator")
    return a, b, web, db, ann, ben


def names(items: list[dict]) -> set[str]:
    return {item["name"] for item in items}


async def test_an_owner_gets_every_person_server_group_and_tag(api, clock):
    a, b, web, db, ann, ben = await two_groups()
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        body = ok(await client.get(ROUTE))

    assert {"Ann", "Ben", "owner"} <= names(body["people"])
    assert {"id": str(ann.id), "name": "Ann"} in body["people"]
    assert body["servers"] == [
        {"id": str(db.id), "name": "db-01", "group_id": str(b.id)},
        {"id": str(web.id), "name": "web-01", "group_id": str(a.id)},
    ]
    assert body["groups"] == [{"id": str(a.id), "name": "group-a"}, {"id": str(b.id), "name": "group-b"}]
    assert body["tags"] == ["db", "prod", "web"]
    assert body["systems"] == list(SYSTEM_COMPONENTS)
    assert body["categories"] == [{"key": c.key, "label": c.label} for c in (*CATEGORIES, OTHER)]


async def test_an_admin_of_a_gets_as_people_and_servers_and_not_bs(api, clock):
    a, b, web, db, ann, ben = await two_groups()
    async with signed_in(api, clock, "adam@example.com") as (adam, client):
        await add_grant(adam.id, a.id, "admin")
        body = ok(await client.get(ROUTE))

    assert names(body["people"]) == {"adam", "Ann"}
    assert body["servers"] == [{"id": str(web.id), "name": "web-01", "group_id": str(a.id)}]
    assert body["groups"] == [{"id": str(a.id), "name": "group-a"}]
    assert body["tags"] == ["prod", "web"]


async def test_an_operator_gets_only_themself_and_the_servers_of_their_groups(api, clock):
    a, b, web, db, ann, ben = await two_groups()
    async with signed_in(api, clock, "otto@example.com") as (otto, client):
        await add_grant(otto.id, b.id, "operator")
        body = ok(await client.get(ROUTE))

    assert body["people"] == [{"id": str(otto.id), "name": "otto"}]
    assert body["servers"] == [{"id": str(db.id), "name": "db-01", "group_id": str(b.id)}]
    assert body["groups"] == [{"id": str(b.id), "name": "group-b"}]
    assert body["tags"] == ["db", "prod"]


async def test_actions_profiles_and_models_come_from_the_visible_events_of_the_last_90_days(api, clock):
    a, b = await make_group("group-a"), await make_group("group-b")
    now = datetime.now(UTC)
    await put_event(time=now - timedelta(days=91), action="secret.created", context={"server_group_id": str(a.id)})
    async with signed_in(api, clock, "adam@example.com") as (adam, client):
        await add_grant(adam.id, a.id, "admin")
        await put_event(action="server.created", context={"server_group_id": str(a.id)})
        await put_event(action="server.deleted", context={"server_group_id": str(b.id)})
        await put_event(
            actor=Actor.agent("s-1", "disk-doctor", "openai/megoo-stub"),
            on_behalf_of=Person(id=str(adam.id), name="adam"),
            action="tool_call.run",
            target=Target(type="server", id="x", name="web-01"),
        )
        await put_event(actor=Actor.agent("s-2", "secret-profile", "secret/model"), action="tool_call.run")
        body = ok(await client.get(ROUTE))

    assert "server.created" in body["actions"] and "tool_call.run" in body["actions"]
    assert "server.deleted" not in body["actions"]
    assert "secret.created" not in body["actions"]
    assert body["actions"] == sorted(body["actions"])
    assert body["profiles"] == ["disk-doctor"]
    assert body["models"] == ["openai/megoo-stub"]


async def test_reading_the_options_records_no_search(api, clock):
    async with signed_in(api, clock, "audrey@example.com", "auditor") as (_, client):
        ok(await client.get(ROUTE))
        ok(await client.get(ROUTE))

    assert await events("audit.searched") == []
