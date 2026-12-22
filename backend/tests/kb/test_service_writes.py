"""The service's writes: a person's or an agent session's new entry and new version, the link and state rules, the
redaction of each write and its audit event."""

import asyncio
import json
from uuid import uuid4

import pytest
from auth_helpers import add_grant, events, make_group, make_server, make_user
from conftest import owner_session
from executor_helpers import stored_secret
from fastapi import HTTPException
from kb_helpers import agent_author, draft, entry_server_ids, person_author, save_as
from sqlalchemy import select, text
from vault_door_helpers import refusing_door

from app.core.db import SessionLocal
from app.kb import service
from app.kb.actions import KB_ENTRY_CHANGED, KB_ENTRY_CREATED
from app.kb.models import KbEntry, KbVersion
from app.vault.door import use_door

GROUP_KEY = "group-wide-value"


@pytest.fixture
async def world(vault_door, clock):
    """A group with two servers and a secret, another group with a server, and an Admin of the group."""
    group = await make_group("kb writes")
    web = await make_server(group.id, "web-1")
    db1 = await make_server(group.id, "db-1")
    elsewhere = await make_group("kb elsewhere")
    far = await make_server(elsewhere.id, "far-1")
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=group.id)
    admin, _ = await make_user(email="ada@example.com", name="Ada Admin", platform_role=None)
    await add_grant(admin.id, group.id, "admin")
    return {"group": group.id, "web": web.id, "db": db1.id, "far": far.id, "admin": admin}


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


async def kb_counts() -> tuple[int, int]:
    async with owner_session() as db:
        entries = await db.scalar(text("SELECT count(*) FROM kb_entries"))
        versions = await db.scalar(text("SELECT count(*) FROM kb_versions"))
        return entries, versions


async def test_an_admins_new_entry_is_verified_by_its_author(world, clock):
    person = await person_author(world["admin"])
    body = f"Port 80 was taken; the key {GROUP_KEY} was fine."

    saved = await save_as(
        person, service.create, world["group"], "resolution", draft(body=body, server_ids=[world["web"]])
    )

    first = await version(saved.entry.id, 1)
    assert (first.verified_at, first.verified_by_id, first.verified_by_name) == (clock.now, person.user.id, "Ada Admin")
    assert (first.author_type, first.author_user_id, first.author_name) == ("human", person.user.id, "Ada Admin")
    assert first.agent_session_id is None
    assert first.body == "Port 80 was taken; the key [REDACTED:GROUP_KEY] was fine."
    assert (first.redacted, first.masked, first.restored_from) == (1, 0, None)
    assert first.servers == [{"id": str(world["web"]), "name": "web-1"}]
    assert saved.markers == ["GROUP_KEY"]

    stored = await entry(saved.entry.id)
    assert (stored.state, stored.current_version, stored.last_verified_version) == ("verified", 1, 1)
    assert stored.last_verified_at == clock.now
    assert stored.embedding is None
    assert stored.profile_server_id is None

    [event] = await events(KB_ENTRY_CREATED)
    assert (event.actor_type, event.actor_id, event.actor_name) == ("human", str(person.user.id), "Ada Admin")
    assert (event.target_type, event.target_id, event.target_name) == (
        "kb_entry",
        str(saved.entry.id),
        "Nginx will not start",
    )
    assert event.context == {"server_group_id": str(world["group"])}
    assert set(event.change) == {
        "type", "title", "tags", "servers", "version", "body_length", "redacted", "masked", "verified"
    }
    assert event.change["servers"] == {"before": None, "after": ["web-1"]}
    assert event.change["verified"] == {"before": None, "after": True}
    assert event.change["body_length"] == {"before": None, "after": len(first.body)}
    assert "Port 80" not in json.dumps(event.change)


async def test_an_agents_new_entry_is_unreviewed(world):
    agent = await agent_author(world["admin"])

    saved = await save_as(agent, service.create, world["group"], "resolution", draft())

    first = await version(saved.entry.id, 1)
    assert (first.author_type, first.agent_session_id) == ("agent", agent.session.id)
    assert (first.author_user_id, first.author_name) == (world["admin"].id, "probe")
    assert (first.verified_at, first.verified_by_id, first.verified_by_name) == (None, None, None)
    stored = await entry(saved.entry.id)
    assert (stored.state, stored.last_verified_at, stored.last_verified_version) == ("unreviewed", None, None)

    [event] = await events(KB_ENTRY_CREATED)
    assert (event.actor_type, event.actor_id, event.actor_name) == ("agent", str(agent.session.id), "probe")
    assert (event.on_behalf_of_id, event.on_behalf_of_name) == (str(world["admin"].id), "Ada Admin")
    assert event.context == {
        "server_group_id": str(world["group"]),
        "agent_session_id": str(agent.session.id),
    }
    assert event.change["verified"] == {"before": None, "after": False}


async def test_an_agents_secret_like_text_is_masked(world):
    agent = await agent_author(world["admin"])

    saved = await save_as(agent, service.create, world["group"], "resolution", draft(body="password=hunter2hunter2"))

    first = await version(saved.entry.id, 1)
    assert (first.body, first.masked) == ("password=[SECRET-LIKE]", 1)


async def test_an_agents_change_of_a_verified_entry_becomes_current_and_unreviewed(world, clock):
    person = await person_author(world["admin"])
    created = await save_as(person, service.create, world["group"], "resolution", draft())
    verified_at = clock.now
    clock.advance(minutes=5)
    agent = await agent_author(world["admin"])

    changed = await save_as(agent, service.change, created.entry.id, draft(body="Port 80 was taken by apache."), 1)

    stored = await entry(changed.entry.id)
    assert (stored.current_version, stored.state) == (2, "unreviewed")
    assert (stored.last_verified_version, stored.last_verified_at) == (1, verified_at)
    assert (await version(stored.id, 2)).body == "Port 80 was taken by apache."

    [event] = await events(KB_ENTRY_CHANGED)
    assert event.change["version"] == {"before": 1, "after": 2}
    assert event.change["verified"] == {"before": True, "after": False}
    assert "title" not in event.change


async def test_a_change_names_its_base_version(world):
    person = await person_author(world["admin"])
    created = await save_as(person, service.create, world["group"], "resolution", draft())
    await save_as(person, service.change, created.entry.id, draft(body="Second."), 1)

    error = await refused(save_as(person, service.change, created.entry.id, draft(body="Third."), 1))

    assert (error.status_code, error.detail) == (409, "version_conflict")
    assert (await entry(created.entry.id)).current_version == 2


async def test_a_change_of_a_missing_entry_is_not_found(world):
    person = await person_author(world["admin"])

    error = await refused(save_as(person, service.change, uuid4(), draft(), 1))

    assert (error.status_code, error.detail) == (404, "not_found")


async def test_a_new_version_clears_the_embedding(world):
    person = await person_author(world["admin"])
    created = await save_as(person, service.create, world["group"], "resolution", draft())
    async with owner_session() as db:
        await db.execute(text("UPDATE kb_entries SET embedding = '[1, 2, 3]' WHERE id = :id"), {"id": created.entry.id})
        await db.commit()

    await save_as(person, service.change, created.entry.id, draft(body="Second."), 1)

    async with owner_session() as db:
        query = text("SELECT embedding IS NULL FROM kb_entries WHERE id = :id")
        empty = await db.scalar(query, {"id": created.entry.id})
    assert empty


async def test_links_must_fit(world):
    person = await person_author(world["admin"])
    owner, _ = await make_user(email="olga@example.com", name="Olga Owner")
    platform_person = await person_author(owner)
    agent = await agent_author(world["admin"])

    cases = [
        (person, world["group"], "resolution", [world["far"]], "unknown_server"),
        (platform_person, None, "runbook", [world["web"]], "platform_entry_has_servers"),
        (person, world["group"], "server_profile", [], "profile_needs_one_server"),
        (person, world["group"], "server_profile", [world["web"], world["db"]], "profile_needs_one_server"),
        (person, world["group"], "interaction_summary", [], "type_not_writable"),
    ]
    for author, group, entry_type, servers, reason in cases:
        error = await refused(save_as(author, service.create, group, entry_type, draft(server_ids=servers)))
        assert (error.status_code, error.detail) == (422, reason)
    assert await kb_counts() == (0, 0)

    summary = await save_as(
        agent, service.create, world["group"], "interaction_summary", draft(server_ids=[world["web"]])
    )
    assert summary.entry.type == "interaction_summary"


async def test_a_change_keeps_its_links_in_the_entrys_group(world):
    person = await person_author(world["admin"])
    created = await save_as(person, service.create, world["group"], "resolution", draft())

    error = await refused(save_as(person, service.change, created.entry.id, draft(server_ids=[world["far"]]), 1))

    assert (error.status_code, error.detail) == (422, "unknown_server")


async def test_a_profile_names_its_server(world):
    person = await person_author(world["admin"])

    saved = await save_as(person, service.create, world["group"], "server_profile", draft(server_ids=[world["web"]]))

    assert (await entry(saved.entry.id)).profile_server_id == world["web"]


async def test_a_server_has_one_profile(world):
    person = await person_author(world["admin"])
    first = await save_as(person, service.create, world["group"], "server_profile", draft(server_ids=[world["web"]]))

    error = await refused(
        save_as(person, service.create, world["group"], "server_profile", draft(server_ids=[world["web"]]))
    )

    assert error.status_code == 409
    assert error.detail == {"reason": "profile_exists", "entry_id": str(first.entry.id)}
    # A profile's change keeps its own server.
    await save_as(person, service.change, first.entry.id, draft(server_ids=[world["web"]], body="Again."), 1)


async def test_two_concurrent_profiles_for_one_server_end_in_one(world):
    person = await person_author(world["admin"])

    def create():
        return save_as(person, service.create, world["group"], "server_profile", draft(server_ids=[world["web"]]))

    results = await asyncio.gather(create(), create(), return_exceptions=True)

    saved = [r for r in results if isinstance(r, service.Saved)]
    errors = [r for r in results if isinstance(r, HTTPException)]
    assert (len(saved), len(errors)) == (1, 1), results
    assert errors[0].status_code == 409
    assert errors[0].detail == {"reason": "profile_exists", "entry_id": str(saved[0].entry.id)}
    assert await kb_counts() == (1, 1)


async def test_a_persons_secret_like_save_stores_nothing(world):
    person = await person_author(world["admin"])
    body = f"The key {GROUP_KEY}\npassword=hunter2hunter2"

    error = await refused(
        save_as(person, service.create, world["group"], "resolution", draft(title="token=abcdefgh12345678", body=body))
    )

    assert error.status_code == 422
    assert error.detail == {
        "reason": "secret_like",
        "title": "token=abcdefgh12345678",
        "body": "The key [REDACTED:GROUP_KEY]\npassword=hunter2hunter2",
        "findings": [
            {"field": "title", "kind": "assignment", "start": 6, "end": 22},
            {"field": "body", "kind": "assignment", "start": 38, "end": 52},
        ],
    }
    assert await kb_counts() == (0, 0)
    assert await events(KB_ENTRY_CREATED) == []


async def test_an_unclosed_evidence_fence_is_refused(world):
    person = await person_author(world["admin"])

    error = await refused(
        save_as(person, service.create, world["group"], "resolution", draft(body="Seen:\n```evidence web-1\nbind()"))
    )

    assert (error.status_code, error.detail) == (422, "evidence_unclosed")
    assert await kb_counts() == (0, 0)


async def test_a_door_failure_saves_nothing(world):
    person = await person_author(world["admin"])
    use_door(refusing_door())
    try:
        error = await refused(save_as(person, service.create, world["group"], "resolution", draft()))
    finally:
        use_door(None)

    assert (error.status_code, error.detail) == (503, "redaction_unavailable")
    assert await kb_counts() == (0, 0)


async def test_the_entry_copies_follow_the_current_version(world):
    person = await person_author(world["admin"])
    created = await save_as(
        person, service.create, world["group"], "resolution", draft(tags=["nginx"], server_ids=[world["web"]])
    )

    await save_as(
        person,
        service.change,
        created.entry.id,
        draft(title="Apache held port 80", tags=["apache", "nginx"], server_ids=[world["db"], world["web"]]),
        1,
    )

    stored = await entry(created.entry.id)
    assert (stored.title, stored.tags, stored.current_version) == ("Apache held port 80", ["apache", "nginx"], 2)
    assert await entry_server_ids(stored.id) == {world["db"], world["web"]}
    second = await version(stored.id, 2)
    assert second.servers == [{"id": str(world["db"]), "name": "db-1"}, {"id": str(world["web"]), "name": "web-1"}]
    async with SessionLocal() as db:
        numbers = list(await db.scalars(select(KbVersion.number).where(KbVersion.entry_id == stored.id)))
    assert sorted(numbers) == [1, 2]

    [event] = await events(KB_ENTRY_CHANGED)
    assert event.change["title"] == {"before": "Nginx will not start", "after": "Apache held port 80"}
    assert event.change["servers"] == {"before": ["web-1"], "after": ["db-1", "web-1"]}
