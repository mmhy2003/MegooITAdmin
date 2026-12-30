"""Search on the Knowledge base page: the words of a title, a tag or a body, the best match first, with the place of
the words in the body."""

import pytest
from auth_helpers import add_grant, make_group, make_user
from kb_helpers import draft, make_summary, person_author, save_as
from sqlalchemy import select, true, update

from app.core.db import SessionLocal
from app.kb import search, service
from app.kb.models import KbEntry
from app.kb.service import EntryFilters
from app.kb.terms import terms_of
from conftest import owner_session


@pytest.fixture
async def world(vault_door, clock):
    """Groups A and B with an Admin each, as authors with their access."""
    found = {}
    for key, name in (("a", "Ada Admin"), ("b", "Bea Admin")):
        group = await make_group(f"kb group {key}")
        admin, _ = await make_user(email=f"admin_{key}@example.com", name=name, platform_role=None)
        await add_grant(admin.id, group.id, "admin")
        found[key] = (await person_author(admin), group.id)
    return found


async def create(world, title, body="Nothing else.", tags=(), key="a"):
    author, group_id = world[key]
    fields = draft(title=title, body=body, tags=list(tags))
    return (await save_as(author, service.create, group_id, "runbook", fields)).entry


async def listed(world, q, page=1, key="a"):
    async with SessionLocal() as db:
        return await service.list_entries(db, world[key][0].access, EntryFilters(q=q), page)


async def titles(world, q, key="a"):
    return [item.title for item in (await listed(world, q, key=key)).items]


async def test_a_word_only_in_a_body_is_found(world):
    await create(world, "Web server", "The disk was full.")
    await create(world, "Database", "It was slow.")

    assert await titles(world, "DISK") == ["Web server"]


async def test_an_error_code_is_a_phrase(world):
    await create(world, "Together", "It failed with ORA-12541 at night.")
    await create(world, "Apart", "The ora listener has process 12541.")

    assert await titles(world, "ORA-12541") == ["Together"]


async def test_a_word_inside_a_path_is_found(world):
    await create(world, "Logs", "See /var/log/nginx/error.log first.")

    assert await titles(world, "nginx") == ["Logs"]


async def test_every_term_is_needed(world):
    await create(world, "Both", "The disk of nginx.")
    await create(world, "One", "The disk of apache.")
    await create(world, "Other", "The port of nginx.")

    assert await titles(world, "disk nginx") == ["Both"]


async def test_a_title_comes_before_a_body_then_the_newest_updated(world, clock):
    await create(world, "Listener down")
    for title in ("Older", "Newer"):
        clock.advance(minutes=1)
        await create(world, title, "Restart the listener.")

    assert await titles(world, "listener") == ["Listener down", "Newer", "Older"]


async def test_a_rarer_word_weighs_more(world):
    rare = await create(world, "First", "server alpha")
    common = await create(world, "Second", "server beta")
    await create(world, "Third", "beta")

    async with SessionLocal() as db:
        found = await search.keywords(db, [true()], terms_of("server alpha beta"))
        scores = dict((await db.execute(select(KbEntry.id, found.score))).all())

    assert scores[rare.id] > scores[common.id] > 0


async def test_keywords_tell_any_every_and_code_apart(world):
    every = await create(world, "First", "ORA-12541 on the disk")
    code = await create(world, "Second", "ORA-12541 alone")
    word = await create(world, "Third", "the disk alone")
    none = await create(world, "Fourth", "nothing")

    async with SessionLocal() as db:
        found = await search.keywords(db, [true()], terms_of("ORA-12541 disk"))
        rows = await db.execute(select(KbEntry.id, found.any, found.every, found.code))
        plain = await search.keywords(db, [true()], terms_of("disk"))
        coded = list(await db.scalars(select(KbEntry.id).where(plain.code)))

    assert {row[0]: tuple(row[1:]) for row in rows} == {
        every.id: (True, True, True),
        code.id: (True, False, True),
        word.id: (True, False, False),
        none.id: (False, False, False),
    }
    assert coded == []


async def rare_in(query):
    """By title, how many rare terms of the query each entry holds and whether one of them is a code."""
    async with SessionLocal() as db:
        found = await search.keywords(db, [true()], terms_of(query))
        rows = await db.execute(select(KbEntry.title, found.rare, found.rare_code))
        return {title: (rare, code) for title, rare, code in rows}


async def test_a_word_most_entries_hold_is_not_rare(world):
    for n in range(6):
        await create(world, f"Disk {n}", "The disk.")
    await create(world, "Both", "A runaway filled the disk.")
    await create(world, "Code", "It failed with ORA-12541.")

    found = await rare_in("disk runaway ORA-12541")

    assert found == {f"Disk {n}": (0, False) for n in range(6)} | {"Both": (1, False), "Code": (1, True)}


async def test_a_code_most_entries_hold_is_not_rare(world):
    for n in range(6):
        await create(world, f"Code {n}", "It failed with ORA-12541.")

    assert set((await rare_in("ORA-12541")).values()) == {(0, False)}


async def test_common_words_and_bare_numbers_are_never_rare(world):
    await create(world, "Entry", "Please check the server at 90: a runaway.")

    assert await rare_in("please check server 90") == {"Entry": (0, False)}
    assert await rare_in("please check server 90 runaway") == {"Entry": (1, False)}


async def test_among_many_entries_a_tenth_may_hold_a_rare_word(world):
    for n in range(60):
        await create(world, f"Entry {n}", "alpha beta" if n < 6 else "beta" if n < 7 else "Nothing.")

    found = await rare_in("alpha beta")

    assert (found["Entry 0"], found["Entry 6"]) == ((1, False), (0, False))


async def test_a_part_of_a_tag_or_a_title_is_still_found(world):
    await create(world, "Backups", tags=["postgres"])
    await create(world, "Use -- before a name")
    await create(world, "Dashes", "Only the body holds --.")

    assert await titles(world, "postgr") == ["Backups"]
    assert await titles(world, "ackup") == ["Backups"]
    assert await titles(world, "--") == ["Use -- before a name"]


async def test_an_unseen_groups_entry_is_neither_found_nor_counted(world, clock):
    await create(world, "Alpha", "beta")
    clock.advance(minutes=1)
    await create(world, "Beta", "alpha")
    await create(world, "More", "beta")
    for n in range(4):
        await create(world, f"Hidden {n}", "alpha", key="b")

    # For A's Admin alpha is the rarer word. Counting B's entries would make it the common one, and Beta the first.
    assert await titles(world, "alpha beta") == ["Alpha", "Beta"]
    assert set(await titles(world, "alpha", key="b")) == {"Hidden 0", "Hidden 1", "Hidden 2", "Hidden 3"}


async def test_a_scope_without_a_reader_leaves_every_summary_out(world):
    entry = await create(world, "Entry", "The disk was full.")
    user, _ = await make_user(email="reader@example.com", name="Rea Reader", platform_role=None)
    await make_summary(user, body="The disk was full.")
    orphan = await make_summary(user, body="The disk was full.")
    async with owner_session() as session:  # as after its person was deleted
        await session.execute(update(KbEntry).where(KbEntry.id == orphan.id).values(reader_user_id=None))
        await session.commit()

    async with SessionLocal() as db:
        found = await db.scalars(select(KbEntry.id).where(*search.conditions(search.Scope(groups=None))))
        assert list(found) == [entry.id]


async def test_an_excerpt_shows_where_the_words_are(world):
    await create(world, "Oracle", "It failed with ORA-12541 at night.")

    [item] = (await listed(world, "ora-12541")).items
    assert [piece.text for piece in item.excerpt if piece.match] == ["ORA-12541"]
    assert "".join(piece.text for piece in item.excerpt) == "It failed with ORA-12541 at night."
    for nothing in (None, "", "  "):
        [item] = (await listed(world, nothing)).items
        assert item.excerpt is None


async def test_an_excerpt_is_of_the_current_version(world):
    entry = await create(world, "Disk", "The old disk.")
    await save_as(world["a"][0], service.change, entry.id, draft(title="Disk", body="The new disk.", tags=[]), 1)

    [item] = (await listed(world, "disk")).items
    assert "".join(piece.text for piece in item.excerpt) == "The new disk."


async def test_no_entries_have_no_bodies(world):
    async with SessionLocal() as db:
        assert await service.current_bodies(db, []) == {}


async def test_the_pages_of_a_search_repeat_nothing(world):
    created = {(await create(world, f"Entry {n}", "The disk was full.")).id for n in range(101)}

    first, second = await listed(world, "disk"), await listed(world, "disk", page=2)

    assert (len(first.items), first.has_more) == (100, True)
    assert (len(second.items), second.has_more) == (1, False)
    assert {item.id for item in first.items + second.items} == created
