"""A server that moves to another group or is deleted leaves its entries: its links go, and a server profile left
without its server stays in its group as a normal entry, without the facts. One whose notes nobody wrote goes with its
server, and the next pass over the facts gives a moved server a new one."""

from uuid import UUID

import pytest
from approvals_helpers import as_role
from auth_helpers import events, make_group, make_server, signed_in
from kb_helpers import draft, entry_server_ids, monitored, person_author, save_as
from sqlalchemy import select

from app.core.db import SessionLocal
from app.kb import facts, service
from app.kb.actions import KB_ENTRY_DELETED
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


async def profile_of(server_id) -> KbEntry | None:
    async with SessionLocal() as db:
        return await db.scalar(select(KbEntry).where(KbEntry.profile_server_id == server_id))


async def leave(world, server_id, how: str) -> None:
    """Moves the server to group B, or deletes it."""
    server = f"/api/servers/{server_id}"
    if how == "moved":
        response = await world["client"].patch(server, json={"group_id": str(world["b"])})
    else:
        response = await world["client"].delete(server)
    assert response.is_success, response.text


async def found(world, word: str) -> list[str]:
    answer = (await world["client"].get("/api/kb/entries", params={"q": word})).json()
    return [item["id"] for item in answer["items"]]


async def with_notes(world, name: str) -> tuple[UUID, dict]:
    """A monitored server of group A with facts, and its automatic profile in which the Owner wrote notes."""
    server = await monitored(world["a"], name)
    assert await facts.run_pass() == 1
    profile = await profile_of(server.id)
    notes = {"title": name, "body": "Restart nginx last.", "server_ids": [str(server.id)], "base_version": 1}
    saved = await world["client"].put(f"/api/kb/entries/{profile.id}", json=notes)
    assert saved.status_code == 200, saved.text
    assert saved.json()["facts"] is not None
    return server.id, saved.json()


async def test_a_moved_server_leaves_its_notes_and_takes_no_facts(world):
    server_id, before = await with_notes(world, "app-01")

    await leave(world, server_id, "moved")

    after = await read(world["client"], before["id"])
    assert (after["body"], after["facts"], after["servers"]) == ("Restart nginx last.", None, [])
    kept = ("group_id", "state", "current_version", "updated_at", "last_verified")
    assert {name: after[name] for name in kept} == {name: before[name] for name in kept}
    assert await as_role("SELECT count(*) FROM kb_facts") == 0
    assert await events(KB_ENTRY_DELETED) == []

    assert await facts.run_pass() == 1
    new = await read(world["client"], (await profile_of(server_id)).id)
    assert new["id"] != before["id"]
    assert (new["group_id"], new["body"], new["state"]) == (str(world["b"]), "", "platform")
    assert new["facts"]["lines"] == before["facts"]["lines"]


@pytest.mark.parametrize("how", ["moved", "deleted"])
async def test_the_old_profile_is_no_longer_found_by_its_facts(world, how):
    server_id, profile = await with_notes(world, "app-01")
    assert await found(world, "bookworm") == await found(world, "restart") == [profile["id"]]

    await leave(world, server_id, how)

    assert await found(world, "bookworm") == []
    assert await found(world, "restart") == [profile["id"]]


@pytest.mark.parametrize("how", ["moved", "deleted"])
async def test_an_empty_automatic_profile_goes_with_its_server(world, how):
    server = await monitored(world["a"], "app-01")
    assert await facts.run_pass() == 1
    old = await profile_of(server.id)

    await leave(world, server.id, how)

    assert await stored(old.id) is None
    [deleted] = await events(KB_ENTRY_DELETED)
    assert (deleted.actor_type, deleted.actor_name) == ("system", "backend")
    assert (deleted.target_id, deleted.target_name) == (str(old.id), "app-01")
    assert deleted.context["server_group_id"] == str(world["a"])
    assert deleted.change["servers"] == {"before": ["app-01"], "after": None}
    assert await facts.run_pass() == (1 if how == "moved" else 0)
    new = await profile_of(server.id)
    assert (None if new is None else new.server_group_id) == (world["b"] if how == "moved" else None)


async def test_a_moved_server_takes_its_facts_off_an_entry_that_let_it_go(world):
    server_id, profile = await with_notes(world, "app-01")
    unlinked = {"title": "app-01", "body": "Restart nginx last.", "server_ids": [], "base_version": 2}
    assert (await world["client"].put(f"/api/kb/entries/{profile['id']}", json=unlinked)).status_code == 200

    await leave(world, server_id, "moved")

    assert await as_role("SELECT count(*) FROM kb_facts") == 0
    assert (await stored(profile["id"])).server_group_id == world["a"]
