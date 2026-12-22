"""A server that moves to another group or is deleted leaves its entries: its links go, and a server profile left
without its server stays in its group as a normal entry."""

import pytest
from auth_helpers import make_group, make_server, signed_in
from kb_helpers import draft, entry_server_ids, person_author, save_as

from app.core.db import SessionLocal
from app.kb import service
from app.kb.models import KbEntry

OWNER = "owner@example.com"


@pytest.fixture
async def world(api, clock, vault_door):
    """Groups A and B, web-01 and db-01 in A, an Owner signed in, a resolution linking both servers and a server
    profile of web-01, both written by the Owner."""
    a = await make_group("A")
    b = await make_group("B")
    web = await make_server(a.id, "web-01")
    db1 = await make_server(a.id, "db-01")
    async with signed_in(api, clock, OWNER, "owner") as (owner, client):
        author = await person_author(owner)
        linked = await save_as(author, service.create, a.id, "resolution", draft(server_ids=[web.id, db1.id]))
        profile = await save_as(author, service.create, a.id, "server_profile", draft(server_ids=[web.id]))
        yield {
            "client": client,
            "a": a.id,
            "b": b.id,
            "web": web.id,
            "db": db1.id,
            "entry": linked.entry.id,
            "profile": profile.entry.id,
        }


async def stored(entry_id) -> KbEntry:
    async with SessionLocal() as db:
        return await db.get(KbEntry, entry_id)


async def read(client, entry_id) -> dict:
    response = await client.get(f"/api/kb/entries/{entry_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_moving_a_server_removes_its_links_to_entries(world):
    client = world["client"]

    response = await client.patch(f"/api/servers/{world['web']}", json={"group_id": str(world["b"])})

    assert response.status_code == 200, response.text
    assert await entry_server_ids(world["entry"]) == {world["db"]}
    assert await entry_server_ids(world["profile"]) == set()
    profile = await stored(world["profile"])
    assert (profile.profile_server_id, profile.server_group_id) == (None, world["a"])
    read_back = await read(client, world["profile"])
    assert (read_back["group_id"], read_back["servers"]) == (str(world["a"]), [])
    assert [s["name"] for s in (await read(client, world["entry"]))["servers"]] == ["db-01"]


async def test_deleting_a_server_removes_its_links(world):
    client = world["client"]

    response = await client.delete(f"/api/servers/{world['web']}")

    assert response.status_code == 204, response.text
    assert [s["name"] for s in (await read(client, world["entry"]))["servers"]] == ["db-01"]
    read_back = await read(client, world["profile"])
    assert (read_back["group_id"], read_back["servers"]) == (str(world["a"]), [])
    assert (await stored(world["profile"])).profile_server_id is None


async def test_a_profile_without_its_server_is_a_normal_entry(world):
    client = world["client"]
    assert (await client.delete(f"/api/servers/{world['web']}")).status_code == 204
    profile = f"/api/kb/entries/{world['profile']}"

    kept = await client.put(profile, json={"title": "web-01", "body": "Gone.", "server_ids": [], "base_version": 1})
    assert kept.status_code == 200, kept.text
    assert (kept.json()["servers"], (await stored(world["profile"])).profile_server_id) == ([], None)

    relinked = await client.put(
        profile, json={"title": "db-01", "body": "Now db.", "server_ids": [str(world["db"])], "base_version": 2}
    )
    assert relinked.status_code == 200, relinked.text
    assert [s["name"] for s in relinked.json()["servers"]] == ["db-01"]
    assert (await stored(world["profile"])).profile_server_id == world["db"]


async def test_a_profile_still_names_one_server_when_created_and_at_most_one_when_changed(world):
    client = world["client"]
    new = {"group_id": str(world["a"]), "type": "server_profile", "title": "db-01", "body": "A database."}

    created = await client.post("/api/kb/entries", json=new | {"server_ids": []})
    assert (created.status_code, created.json()["detail"]) == (422, "profile_needs_one_server")

    both = [str(world["web"]), str(world["db"])]
    changed = await client.put(
        f"/api/kb/entries/{world['profile']}",
        json={"title": "web-01", "body": "Two.", "server_ids": both, "base_version": 1},
    )
    assert (changed.status_code, changed.json()["detail"]) == (422, "profile_needs_one_server")
    assert (await stored(world["profile"])).current_version == 1
