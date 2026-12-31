"""Hybrid search: the entries that hold the query's words merged with those that are near its meaning, best first, for
a set of groups, servers, a type and tags."""

from types import SimpleNamespace

import pytest
from auth_helpers import make_group, make_server, make_user
from embedding_stub import DIMENSIONS, numbers
from kb_helpers import agent_author, draft, person_author, save_as

from app.core.db import SessionLocal
from app.kb import service
from app.kb.models import KbPassage, KbVersion
from app.kb.passages import split
from app.kb.search import QueryEmbedding, Scope, conditions, search
from app.kb.terms import terms_of
from conftest import owner_session

EVERYWHERE = Scope(groups=None)


@pytest.fixture
async def world(vault_door, clock):
    """An Owner and an agent session of theirs as authors, and groups A and B."""
    user, _ = await make_user()
    a, b = await make_group("kb group a"), await make_group("kb group b")
    return SimpleNamespace(person=await person_author(user), agent=await agent_author(user), a=a.id, b=b.id)


async def create(author, group_id, title, body, *, type="runbook", tags=(), servers=()):
    fields = draft(title=title, body=body, tags=list(tags), server_ids=[server.id for server in servers])
    return (await save_as(author, service.create, group_id, type, fields)).entry


async def prepare(entry, generation=1, dimensions=DIMENSIONS):
    """Stores the passages of the entry's current version, each embedded after the title, as the gateway's loop does."""
    async with owner_session() as session:
        body = (await session.get(KbVersion, (entry.id, entry.current_version))).body
        session.add_all(
            KbPassage(
                entry_id=entry.id,
                number=number,
                version=entry.current_version,
                generation=generation,
                start_at=start,
                end_at=end,
                embedding=numbers(f"{entry.title}\n\n{body[start:end]}")[:dimensions],
            )
            for number, (start, end) in enumerate(split(body))
        )
        await session.commit()


def asked(query):
    return QueryEmbedding(numbers(query), 1)


async def hits_of(clock, words="", meaning=None, scope=EVERYWHERE):
    """The hits for the words of one query and the meaning of another; no meaning is a model that is off."""
    embedding = None if meaning is None else asked(meaning)
    async with SessionLocal() as db:
        return await search(db, conditions(scope), terms_of(words), embedding, clock.now)


@pytest.mark.parametrize("query", ["ORA-12541", "oracle database ORA-12541"])
async def test_an_error_code_goes_above_entries_nearer_by_meaning(world, clock, query):
    # Unreviewed, so the lift of the three verified entries is not enough either.
    code = await create(world.agent, world.a, "Night job", "The web proxy lost its disk: ORA-12541.")
    others = [
        await create(world.person, world.a, f"Oracle database {n}", "The sql listener of postgres.") for n in range(3)
    ]
    for entry in (code, *others):
        await prepare(entry)

    assert [hit.entry_id for hit in await hits_of(clock, meaning=query)][-1] == code.id
    first = (await hits_of(clock, query, query))[0]
    assert (first.entry_id, first.words, first.meaning) == (code.id, True, True)


async def test_an_entry_without_a_word_of_the_query_is_found_by_meaning(world, clock):
    entry = await create(world.person, world.a, "Backups stopped", "No space left on the disk.")
    other = await create(world.person, world.a, "Browser warning", "Renew the certificate.")
    for each in (entry, other):
        await prepare(each)

    first = (await hits_of(clock, "storage is full", "storage is full"))[0]

    assert (first.entry_id, first.words, first.meaning) == (entry.id, False, True)


async def test_a_fix_in_the_last_section_is_found(world, clock):
    filler = "Check the next item of the list and write down what you see. " * 4
    sections = [f"## Part {n}\n\n{filler}" for n in range(29)] + ["## Part 29\n\nRenew the expired certificate."]
    body = "\n\n".join(sections)
    runbook = await create(world.person, world.a, "Monthly check", body)
    near = await create(world.person, world.a, "Proxy", "The nginx port for https.")
    for entry in (runbook, near):
        await prepare(entry)

    first = (await hits_of(clock, meaning="tls"))[0]

    assert first.entry_id == runbook.id
    start, end = first.passage
    assert "Renew the expired certificate." in body[start:end]
    assert end - start < len(body) / 10


async def test_a_verified_entry_goes_above_an_equal_newer_one_until_it_is_stale(world, clock):
    verified = await create(world.person, world.a, "Disk full", "Empty the disk.")
    clock.advance(minutes=1)
    unreviewed = await create(world.agent, world.a, "Disk full", "Empty the disk.")
    for entry in (verified, unreviewed):
        await prepare(entry)

    assert [hit.entry_id for hit in await hits_of(clock, "disk", "disk")] == [verified.id, unreviewed.id]
    clock.advance(days=181)
    assert [hit.entry_id for hit in await hits_of(clock, "disk", "disk")] == [unreviewed.id, verified.id]


async def test_without_an_embedding_only_words_are_searched(world, clock):
    entry = await create(world.person, world.a, "Backups", "The disk is full.")
    near = await create(world.person, world.a, "Uploads", "No space left.")
    for each in (entry, near):
        await prepare(each)

    [hit] = await hits_of(clock, "disk")

    assert (hit.entry_id, hit.words, hit.meaning, hit.passage) == (entry.id, True, False, None)


async def test_a_hit_says_how_strong_its_match_is(world, clock):
    entry = await create(world.person, world.a, "Night job", "A runaway filled the disk: ORA-12541.")
    near = await create(world.person, world.a, "Uploads", "No space left.")
    worded = await create(world.person, world.a, "Not prepared", "The runaway came back.")
    for each in (entry, near):
        await prepare(each)

    hits = {hit.entry_id: hit for hit in await hits_of(clock, "runaway ORA-12541", "Uploads\n\nNo space left.")}

    assert [(hits[each.id].code, hits[each.id].rare) for each in (entry, near, worded)] == [
        (True, 2), (False, 0), (False, 1),
    ]
    assert hits[near.id].distance == pytest.approx(0, abs=1e-6)
    assert hits[near.id].distance < hits[entry.id].distance
    assert hits[worded.id].distance is None


async def test_an_entry_without_passages_is_found_by_words(world, clock):
    entry = await create(world.person, world.a, "Backups", "The disk is full.")

    [hit] = await hits_of(clock, "disk", "disk")

    assert (hit.entry_id, hit.words, hit.meaning, hit.passage) == (entry.id, True, False, None)
    assert await hits_of(clock, meaning="disk") == []


async def test_passages_of_another_model_or_version_are_skipped(world, clock):
    ready = await create(world.person, world.a, "Ready", "The disk is full.")
    await prepare(ready)
    await prepare(await create(world.person, world.a, "Another generation", "The disk is full."), generation=2)
    await prepare(await create(world.person, world.a, "Another size", "The disk is full."), dimensions=8)
    changed = await create(world.person, world.a, "Another version", "The disk is full.")
    await prepare(changed)
    fields = draft(title="Another version", body="The disk is new.", tags=[])
    await save_as(world.person, service.change, changed.id, fields, 1)

    assert [hit.entry_id for hit in await hits_of(clock, meaning="disk")] == [ready.id]


async def test_the_scope_limits_words_and_meaning_alike(world, clock):
    web, db = await make_server(world.a, "web-1"), await make_server(world.a, "db-1")
    entries = [
        await create(world.person, None, "platform", "The disk.", tags=["disk"]),
        await create(world.person, world.a, "of web", "The disk.", servers=[web], tags=["disk", "nginx"]),
        await create(world.person, world.a, "of db", "The disk.", servers=[db], type="resolution"),
        await create(world.person, world.a, "of both", "The disk.", servers=[web, db], type="resolution"),
        await create(world.person, world.a, "of no server", "The disk.", tags=["nginx"]),
        await create(world.person, world.b, "of B", "The disk.", tags=["disk", "nginx", "ssd"]),
    ]
    for entry in entries:
        await prepare(entry)
    titles = {entry.id: entry.title for entry in entries}

    async def found(**scope):
        hits = await hits_of(clock, "disk", "disk", Scope(**({"groups": None} | scope)))
        assert all(hit.words and hit.meaning for hit in hits)
        return {titles[hit.entry_id] for hit in hits}

    of_a = {"of web", "of db", "of both", "of no server"}
    assert await found() == {"platform", "of B"} | of_a
    assert await found(groups=frozenset({world.a})) == {"platform"} | of_a
    assert await found(groups=frozenset()) == {"platform"}
    assert await found(closed=frozenset({world.a})) == {"platform", "of B"}
    assert await found(groups=frozenset({world.a, world.b}), closed=frozenset({world.a})) == {"platform", "of B"}
    assert await found(servers=(web,)) == {"platform", "of web", "of both", "of no server"}
    assert await found(servers=(web, db)) == {"platform"} | of_a
    assert await found(type="resolution") == {"of db", "of both"}
    assert await found(tags=("disk", "nginx")) == {"of web", "of B"}
    assert await found(groups=frozenset({world.a}), servers=(web,), type="runbook", tags=("nginx",)) == {
        "of web",
        "of no server",
    }
