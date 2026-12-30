"""The service's review writes: an Admin verifies an entry's current version, restores an older one as a new version,
and deletes an entry with its versions and links. And the resolutions that worked twice wait for one to promote them."""

import json

import pytest
from auth_helpers import add_grant, events, make_group, make_server, make_user
from conftest import owner_session
from fastapi import HTTPException
from kb_helpers import agent_author, draft, entry_server_ids, make_worked, person_author, save_as
from sqlalchemy import text

from app.core.db import SessionLocal
from app.kb import service
from app.kb.actions import KB_ENTRY_DELETED, KB_ENTRY_RESTORED, KB_ENTRY_VERIFIED
from app.kb.models import KbEntry, KbVersion


@pytest.fixture
async def world(vault_door, clock):
    """A group with two servers and an Admin of the group."""
    group = await make_group("kb review")
    web = await make_server(group.id, "web-1")
    db1 = await make_server(group.id, "db-1")
    admin, _ = await make_user(email="ada@example.com", name="Ada Admin", platform_role=None)
    await add_grant(admin.id, group.id, "admin")
    return {"group": group.id, "server": web, "web": web.id, "db": db1.id, "admin": admin}


async def version(entry_id, number) -> KbVersion:
    async with SessionLocal() as db:
        return await db.get(KbVersion, (entry_id, number))


async def entry(entry_id) -> KbEntry:
    async with SessionLocal() as db:
        return await db.get(KbEntry, entry_id)


async def refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        await call
    return raised.value


async def write_as(author, write, *args):
    """Calls a review write (verify, restore, delete) as the person in a session of its own, and commits."""
    async with SessionLocal() as db:
        result = await write(db, author, *args)
        await db.commit()
        return result


async def an_agents_entry(world):
    """An unreviewed entry: version 1 written by an agent session of the Admin's colleague."""
    colleague, _ = await make_user(email="carl@example.com", name="Carl Colleague", platform_role=None)
    agent = await agent_author(colleague)
    return (await save_as(agent, service.create, world["group"], "resolution", draft())).entry


async def test_an_admin_verifies_an_agents_version(world, clock):
    created = await an_agents_entry(world)
    person = await person_author(world["admin"])
    clock.advance(minutes=5)

    verified = await write_as(person, service.verify, created.id, 1)

    assert verified.id == created.id
    first = await version(created.id, 1)
    assert (first.verified_at, first.verified_by_id, first.verified_by_name) == (clock.now, person.user.id, "Ada Admin")
    assert first.author_type == "agent"
    stored = await entry(created.id)
    assert (stored.state, stored.current_version) == ("verified", 1)
    assert (stored.last_verified_at, stored.last_verified_version) == (clock.now, 1)

    [event] = await events(KB_ENTRY_VERIFIED)
    assert (event.actor_type, event.actor_id, event.actor_name) == ("human", str(person.user.id), "Ada Admin")
    assert (event.target_type, event.target_id, event.target_name) == ("kb_entry", str(created.id), created.title)
    assert event.context == {"server_group_id": str(world["group"])}
    assert event.change == {"version": 1, "last_verified_at": {"before": None, "after": clock.now.isoformat()}}


async def test_verify_names_the_current_version(world):
    created = await an_agents_entry(world)
    person = await person_author(world["admin"])
    # An agent wrote a newer version meanwhile.
    agent = await agent_author(world["admin"])
    await save_as(agent, service.change, created.id, draft(body="Port 80 was taken by apache."), 1)

    error = await refused(write_as(person, service.verify, created.id, 1))

    assert (error.status_code, error.detail) == (409, "version_conflict")
    assert (await version(created.id, 1)).verified_at is None
    assert (await entry(created.id)).state == "unreviewed"
    assert await events(KB_ENTRY_VERIFIED) == []


async def test_verify_again_moves_only_the_date(world, clock):
    person = await person_author(world["admin"])
    created = (await save_as(person, service.create, world["group"], "resolution", draft())).entry
    first_date = clock.now
    before = await entry(created.id)
    clock.advance(days=200)

    await write_as(person, service.verify, created.id, 1)

    first = await version(created.id, 1)
    assert (first.verified_at, first.verified_by_id, first.created_at) == (clock.now, person.user.id, first_date)
    stored = await entry(created.id)
    assert (stored.last_verified_at, stored.last_verified_version) == (clock.now, 1)
    assert (stored.state, stored.current_version, stored.updated_at) == ("verified", 1, before.updated_at)
    assert (stored.title, stored.tags) == (before.title, before.tags)
    assert await version(created.id, 2) is None
    [event] = await events(KB_ENTRY_VERIFIED)
    assert event.change["last_verified_at"] == {"before": first_date.isoformat(), "after": clock.now.isoformat()}


async def test_an_admin_may_verify_a_version_written_by_their_own_agent_session(world):
    agent = await agent_author(world["admin"])
    created = (await save_as(agent, service.create, world["group"], "resolution", draft())).entry
    person = await person_author(world["admin"])

    await write_as(person, service.verify, created.id, 1)

    assert (await entry(created.id)).state == "verified"
    assert (await version(created.id, 1)).verified_by_id == world["admin"].id


async def test_restore_adds_a_new_version_with_the_old_content(world, clock):
    person = await person_author(world["admin"])
    created = (
        await save_as(
            person,
            service.create,
            world["group"],
            "resolution",
            draft(title="Nginx held port 80", tags=["nginx"], server_ids=[world["web"]]),
        )
    ).entry
    agent = await agent_author(world["admin"])
    await save_as(
        agent,
        service.change,
        created.id,
        draft(title="Apache held port 80", body="Apache.", tags=["apache"], server_ids=[world["db"]]),
        1,
    )
    clock.advance(minutes=5)

    saved = await write_as(person, service.restore, created.id, 1, 2)

    third = await version(created.id, 3)
    first = await version(created.id, 1)
    assert (third.title, third.body, third.tags) == (first.title, first.body, first.tags)
    assert third.restored_from == 1
    assert (third.author_type, third.author_name) == ("human", "Ada Admin")
    assert (third.verified_at, third.verified_by_id) == (clock.now, person.user.id)
    assert third.servers == [{"id": str(world["db"]), "name": "db-1"}]
    assert await entry_server_ids(created.id) == {world["db"]}
    stored = await entry(saved.entry.id)
    assert (stored.title, stored.current_version, stored.state) == ("Nginx held port 80", 3, "verified")
    assert (stored.last_verified_at, stored.last_verified_version) == (clock.now, 3)

    [event] = await events(KB_ENTRY_RESTORED)
    assert (event.actor_type, event.actor_id) == ("human", str(person.user.id))
    assert event.change["version"] == {"before": 2, "after": 3}
    assert event.change["title"] == {"before": "Apache held port 80", "after": "Nginx held port 80"}
    assert event.change["verified"] == {"before": False, "after": True}
    assert "Port 80" not in json.dumps(event.change)


async def test_restore_of_the_current_version_or_with_a_stale_base_is_refused(world):
    person = await person_author(world["admin"])
    created = (await save_as(person, service.create, world["group"], "resolution", draft())).entry
    await save_as(person, service.change, created.id, draft(body="Second."), 1)

    for number, base in [(2, 2), (1, 1)]:
        error = await refused(write_as(person, service.restore, created.id, number, base))
        assert (error.status_code, error.detail) == (409, "version_conflict")
    assert (await entry(created.id)).current_version == 2
    assert await events(KB_ENTRY_RESTORED) == []


async def test_restore_of_a_profile_whose_server_was_deleted_links_no_server(world):
    person = await person_author(world["admin"])
    created = (
        await save_as(person, service.create, world["group"], "server_profile", draft(server_ids=[world["web"]]))
    ).entry
    await save_as(person, service.change, created.id, draft(body="Second.", server_ids=[world["web"]]), 1)
    async with owner_session() as db:
        await db.execute(text("DELETE FROM servers WHERE id = :id"), {"id": world["web"]})
        await db.commit()

    await save_as(person, service.restore, created.id, 1, 2)

    restored = await entry(created.id)
    assert (restored.current_version, restored.profile_server_id) == (3, None)
    assert (await version(created.id, 3)).restored_from == 1
    assert await entry_server_ids(created.id) == set()
    assert len(await events(KB_ENTRY_RESTORED)) == 1


async def test_restore_of_a_missing_version_is_not_found(world):
    person = await person_author(world["admin"])
    created = (await save_as(person, service.create, world["group"], "resolution", draft())).entry

    error = await refused(write_as(person, service.restore, created.id, 7, 1))

    assert (error.status_code, error.detail) == (404, "not_found")


async def test_restore_of_a_version_with_secret_like_text_is_refused_like_a_save(world):
    person = await person_author(world["admin"])
    created = (await save_as(person, service.create, world["group"], "resolution", draft())).entry
    await save_as(person, service.change, created.id, draft(body="Second."), 1)
    # The scan's rules changed since version 1 was stored.
    async with owner_session() as db:
        query = text("UPDATE kb_versions SET body = 'password=hunter2hunter2' WHERE entry_id = :id AND number = 1")
        await db.execute(query, {"id": created.id})
        await db.commit()

    error = await refused(write_as(person, service.restore, created.id, 1, 2))

    assert error.status_code == 422
    assert error.detail["reason"] == "secret_like"
    assert (await entry(created.id)).current_version == 2
    assert await events(KB_ENTRY_RESTORED) == []


async def test_delete_removes_the_entry_its_versions_and_links(world):
    person = await person_author(world["admin"])
    created = (
        await save_as(
            person, service.create, world["group"], "resolution", draft(server_ids=[world["web"], world["db"]])
        )
    ).entry
    await save_as(person, service.change, created.id, draft(body="Second.", server_ids=[world["web"], world["db"]]), 1)
    await save_as(person, service.change, created.id, draft(body="Third.", server_ids=[world["web"], world["db"]]), 2)

    await write_as(person, service.delete, created.id)

    async with owner_session() as db:
        for table in ("kb_entries", "kb_versions", "kb_entry_servers"):
            assert await db.scalar(text(f"SELECT count(*) FROM {table}")) == 0
    [event] = await events(KB_ENTRY_DELETED)
    assert (event.actor_type, event.actor_id) == ("human", str(person.user.id))
    assert (event.target_type, event.target_id, event.target_name) == ("kb_entry", str(created.id), created.title)
    assert event.context == {"server_group_id": str(world["group"])}
    before = {
        "title": "Nginx will not start",
        "type": "resolution",
        "group": "kb review",
        "servers": ["db-1", "web-1"],
        "versions": 3,
    }
    assert event.change == {key: {"before": value, "after": None} for key, value in before.items()}
    assert "Port 80" not in json.dumps(event.change) and "Third." not in json.dumps(event.change)


async def test_a_review_write_of_a_missing_entry_is_not_found(world):
    person = await person_author(world["admin"])
    missing = (await an_agents_entry(world)).id
    await write_as(person, service.delete, missing)

    for call in (
        write_as(person, service.verify, missing, 1),
        write_as(person, service.restore, missing, 1, 1),
        write_as(person, service.delete, missing),
    ):
        error = await refused(call)
        assert (error.status_code, error.detail) == (404, "not_found")


async def works(world, entry_id, times: int) -> None:
    """The entry worked in so many new sessions of the Admin."""
    for _ in range(times):
        await make_worked(entry_id, (await agent_author(world["admin"])).session.id, world["server"])


async def ready(user) -> list[tuple[str, int]]:
    """The titles and counts of what waits for the person to promote it."""
    access = (await person_author(user)).access
    async with SessionLocal() as db:
        queue = await service.review_queue(db, access)
    return [(waiting.title, waiting.worked_count) for waiting in queue.ready_to_promote]


async def test_a_resolution_that_worked_twice_waits_to_be_promoted(world, clock):
    person = await person_author(world["admin"])

    async def resolution(author, title, group_id=world["group"], type="resolution"):
        clock.advance(minutes=1)
        return (await save_as(author, service.create, group_id, type, draft(title=title))).entry.id

    unreviewed = await resolution(await agent_author(world["admin"]), "Unreviewed")
    await works(world, unreviewed, 1)
    assert await ready(world["admin"]) == []  # once is not enough

    await works(world, unreviewed, 1)
    verified = await resolution(person, "Verified")
    await works(world, verified, 2)
    often = await resolution(person, "Worked most often")
    await works(world, often, 3)
    newest = await resolution(person, "Newest")
    promoted = await resolution(person, "Has a runbook")
    await works(world, promoted, 2)
    runbook = await resolution(person, "The runbook", type="runbook")
    await works(world, newest, 2)
    async with owner_session() as db:
        (await db.get(KbEntry, runbook)).promoted_from_id = promoted
        await db.commit()

    owner, _ = await make_user(email="olive@example.com", name="Olive Owner", platform_role="owner")
    auditor, _ = await make_user(email="aud@example.com", name="Aud Auditor", platform_role="auditor")
    operator, _ = await make_user(email="otto@example.com", name="Otto Operator", platform_role=None)
    await add_grant(operator.id, world["group"], "operator")
    other_admin, _ = await make_user(email="bea@example.com", name="Bea Admin", platform_role=None)
    await add_grant(other_admin.id, (await make_group("kb elsewhere")).id, "admin")
    platform = await resolution(await person_author(owner), "Of the platform", group_id=None)
    await works(world, platform, 2)

    # The most often worked first, then the newest updated.
    waiting = [("Worked most often", 3), ("Newest", 2), ("Verified", 2), ("Unreviewed", 2)]
    assert await ready(world["admin"]) == waiting
    assert await ready(owner) == [waiting[0], ("Of the platform", 2), *waiting[1:]]
    for person_without in (auditor, operator, other_admin):
        assert await ready(person_without) == []
