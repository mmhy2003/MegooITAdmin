"""/api/server-groups/{group_id}/protected-processes: the group's members list its protected process names; the
Owner and the group's Admins add and remove them, each change an audit event."""

from uuid import uuid4

from auth_helpers import add_grant, events, make_group, signed_in
from sqlalchemy import select

from app.core.db import SessionLocal
from app.processes.models import ProtectedProcessName
from app.processes.protected import names_of

OWNER = "owner@example.com"
ADA = "ada@example.com"
BOB = "bob@example.com"


def route(group_id) -> str:
    return f"/api/server-groups/{group_id}/protected-processes"


async def add_name(group_id, name: str) -> None:
    async with SessionLocal() as session:
        session.add(ProtectedProcessName(server_group_id=group_id, name=name))
        await session.commit()


async def rows(group_id) -> list[str]:
    async with SessionLocal() as session:
        query = select(ProtectedProcessName.name).where(ProtectedProcessName.server_group_id == group_id)
        return sorted((await session.scalars(query)).all())


async def test_the_list_starts_empty_and_the_owner_manages_it(api, clock):
    staging = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.get(route(staging.id))

    assert response.status_code == 200, response.text
    assert response.json() == {"can_manage": True, "names": []}


async def test_an_operator_lists_the_names_and_learns_they_cannot_manage(api, clock):
    staging = await make_group("staging")
    await add_name(staging.id, "postgres")
    await add_name(staging.id, "nginx")
    async with signed_in(api, clock, ADA) as (ada, client):
        await add_grant(ada.id, staging.id, "operator")
        response = await client.get(route(staging.id))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["can_manage"] is False
    assert [n["name"] for n in body["names"]] == ["nginx", "postgres"]
    assert all(n["id"] and n["created_at"] for n in body["names"])


async def test_an_admin_adds_a_name_and_it_is_recorded(api, clock):
    staging = await make_group("staging")
    async with signed_in(api, clock, ADA) as (ada, client):
        await add_grant(ada.id, staging.id, "admin")
        response = await client.post(route(staging.id), json={"name": " postgres "})

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "postgres"
    assert await rows(staging.id) == ["postgres"]
    (added,) = await events("protected_processes.name_added")
    assert (added.actor_id, added.result, added.mfa) == (str(ada.id), "success", True)
    assert (added.target_type, added.target_id, added.target_name) == ("server_group", str(staging.id), "staging")
    assert added.change == {"name": {"before": None, "after": "postgres"}}
    assert added.result_detail == {"name_id": body["id"]}


async def test_an_operator_is_403_and_a_person_outside_the_group_is_404(api, clock):
    staging = await make_group("staging")
    await add_name(staging.id, "postgres")
    async with (
        signed_in(api, clock, ADA) as (ada, operator_client),
        signed_in(api, clock, BOB) as (_, outsider_client),
    ):
        await add_grant(ada.id, staging.id, "operator")
        added = await operator_client.post(route(staging.id), json={"name": "nginx"})
        removed = await operator_client.delete(f"{route(staging.id)}/{uuid4()}")
        unseen = await outsider_client.get(route(staging.id))
        unseen_add = await outsider_client.post(route(staging.id), json={"name": "nginx"})

    assert (added.status_code, added.json()) == (403, {"detail": "forbidden"})
    assert (removed.status_code, removed.json()) == (403, {"detail": "forbidden"})
    assert (unseen.status_code, unseen.json()) == (404, {"detail": "not_found"})
    assert (unseen_add.status_code, unseen_add.json()) == (404, {"detail": "not_found"})
    assert await rows(staging.id) == ["postgres"]
    assert await events("protected_processes.name_added") == []


async def test_an_invalid_name_is_422(api, clock):
    staging = await make_group("staging")
    invalid = ("a" * 16, "a b", "", "   ", "a/b", "a\x07b", "a\tb")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        responses = [await client.post(route(staging.id), json={"name": name}) for name in invalid]
        extra = await client.post(route(staging.id), json={"name": "postgres", "extra": 1})
        longest = await client.post(route(staging.id), json={"name": "a" * 15})

    assert [r.status_code for r in responses] == [422] * len(invalid)
    assert extra.status_code == 422
    assert longest.status_code == 201, longest.text
    assert await rows(staging.id) == ["a" * 15]


async def test_a_duplicate_is_409_name_exists(api, clock):
    staging = await make_group("staging")
    await add_name(staging.id, "postgres")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(route(staging.id), json={"name": "postgres"})

    assert (response.status_code, response.json()) == (409, {"detail": "name_exists"})
    assert await events("protected_processes.name_added") == []


async def test_the_51st_name_is_409_too_many_names(api, clock):
    staging = await make_group("staging")
    for n in range(50):
        await add_name(staging.id, f"app-{n}")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(route(staging.id), json={"name": "one-more"})

    assert (response.status_code, response.json()) == (409, {"detail": "too_many_names"})
    assert len(await rows(staging.id)) == 50
    assert await events("protected_processes.name_added") == []


async def test_an_admin_removes_a_name_and_it_is_recorded(api, clock):
    staging = await make_group("staging")
    await add_name(staging.id, "postgres")
    async with signed_in(api, clock, ADA) as (ada, client):
        await add_grant(ada.id, staging.id, "admin")
        (name,) = (await client.get(route(staging.id))).json()["names"]
        removed = await client.delete(f"{route(staging.id)}/{name['id']}")
        again = await client.delete(f"{route(staging.id)}/{name['id']}")

    assert removed.status_code == 204, removed.text
    assert (again.status_code, again.json()) == (404, {"detail": "not_found"})
    assert await rows(staging.id) == []
    (event,) = await events("protected_processes.name_removed")
    assert (event.actor_id, event.target_id, event.target_name) == (str(ada.id), str(staging.id), "staging")
    assert event.change == {"name": {"before": "postgres", "after": None}}
    assert event.result_detail == {"name_id": name["id"]}


async def test_a_name_of_another_group_is_not_found(api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    await add_name(production.id, "postgres")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        (name,) = (await client.get(route(production.id))).json()["names"]
        response = await client.delete(f"{route(staging.id)}/{name['id']}")

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await rows(production.id) == ["postgres"]
    assert await events("protected_processes.name_removed") == []


async def test_names_of_gives_each_asked_group_its_names(api):
    staging = await make_group("staging")
    production = await make_group("production")
    empty = await make_group("empty")
    await add_name(staging.id, "postgres")
    await add_name(staging.id, "nginx")
    await add_name(production.id, "redis-server")

    async with SessionLocal() as session:
        found = await names_of(session, [staging.id, production.id, empty.id])

    assert found == {staging.id: frozenset({"postgres", "nginx"}), production.id: frozenset({"redis-server"})}
