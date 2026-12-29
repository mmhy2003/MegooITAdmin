"""The search vector each save writes: the words of the entry's title, tags and body as stored, by weight."""

import pytest
from auth_helpers import add_grant, make_group, make_user
from conftest import owner_session
from kb_helpers import agent_author, draft, person_author, save_as
from sqlalchemy import text

from app.kb import service

LISTENER = {
    "title": "Listener down",
    "tags": ["oracle"],
    "body": "See /var/log/nginx/error.log: ORA-12541. Диск полон.",
}


@pytest.fixture
async def world(vault_door):
    """A group and its Admin."""
    group = await make_group("kb search")
    admin, _ = await make_user(email="ada@example.com", name="Ada Admin", platform_role=None)
    await add_grant(admin.id, group.id, "admin")
    return {"group": group.id, "admin": admin}


async def read(expression: str, entry_id, **values):
    """The expression over the entry's row, read as the owner."""
    async with owner_session() as db:
        query = text(f"SELECT {expression} FROM kb_entries WHERE id = :id")
        return await db.scalar(query, {"id": entry_id} | values)


async def matches(entry_id, phrase: str, vector: str = "search") -> bool:
    return await read(f"{vector} @@ phraseto_tsquery('simple', :phrase)", entry_id, phrase=phrase)


async def test_a_save_stores_the_words_of_the_title_tags_and_body(world):
    person = await person_author(world["admin"])

    saved = await save_as(person, service.create, world["group"], "runbook", draft(**LISTENER))

    for phrase in ("listener down", "oracle", "ora 12541", "nginx", "диск полон"):
        assert await matches(saved.entry.id, phrase), phrase
    assert not await matches(saved.entry.id, "12541 ora")


async def test_the_titles_words_weigh_more_than_the_tags_and_the_bodys(world):
    person = await person_author(world["admin"])

    saved = await save_as(person, service.create, world["group"], "runbook", draft(**LISTENER))

    for weight, word in (("a", "listener"), ("b", "oracle"), ("d", "nginx")):
        for other in ("listener", "oracle", "nginx"):
            found = await matches(saved.entry.id, other, f"ts_filter(search, '{{{weight}}}')")
            assert found == (other == word), (weight, other)


async def test_a_change_replaces_the_words_of_the_old_version(world):
    person = await person_author(world["admin"])
    created = await save_as(person, service.create, world["group"], "runbook", draft(**LISTENER))

    changed = draft(title="Listener is up", tags=["tns"], body="It was the firewall.")
    await save_as(person, service.change, created.entry.id, changed, 1)

    for phrase in ("listener is up", "tns", "firewall"):
        assert await matches(created.entry.id, phrase), phrase
    for phrase in ("down", "oracle", "12541"):
        assert not await matches(created.entry.id, phrase), phrase


async def test_a_masked_value_is_not_in_the_vector(world):
    agent = await agent_author(world["admin"])

    saved = await save_as(agent, service.create, world["group"], "resolution", draft(body="password=hunter2hunter2"))

    assert await matches(saved.entry.id, "password secret like")
    assert "hunter2" not in await read("search::text", saved.entry.id)
