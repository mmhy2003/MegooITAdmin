"""A person finds exactly what the pages open for them: for each person and index, the documents whose reader list
holds one of the person's tokens are the items the page's own code gives them. A rule that changes in a page and not in
app/search/readers.py fails here, whichever of the two is wrong."""

from datetime import UTC, datetime

from auth_helpers import other_client, sign_in
from kb_helpers import person_author
from search_world import PAGES, PEOPLE, Reader, world  # noqa: F401  (world is a fixture)
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.core.db import SessionLocal
from app.indexer import documents
from app.indexer.documents import Draft
from app.search.indexes import INDEX_OF, INDEXES
from app.search.readers import tokens_of


async def drafts_of(db: AsyncSession, entity: str) -> list[Draft]:
    """Every document of the entity, before redaction, which leaves the reader lists as they are."""
    now = datetime.now(UTC)
    found = await documents.page(db, entity, None, 1000, now)
    return list((await documents.build(db, entity, found, now)).values())


def found_by(access: Access, drafts: list[Draft]) -> set[str]:
    tokens = set(tokens_of(access))
    return {draft.id for draft in drafts if tokens & set(draft.readers)}


async def test_a_person_finds_exactly_what_the_pages_open(
    api, clock, world, indexer_sessions, subtests,  # noqa: F811
):
    """Each person and index is a subtest, in one world: building it takes seconds, and nothing here changes it."""
    for name in PEOPLE:
        access = (await person_author(world.users[name])).access
        async with other_client(api) as browser, SessionLocal() as db, indexer_sessions() as indexer:
            await sign_in(browser, clock, world.totp[name], email=f"{name}@example.com")
            reader = Reader(access, db, browser)
            for index, shown in PAGES.items():
                with subtests.test(person=name, index=index):
                    opened = await shown(reader)
                    entities = [entity for entity, of in INDEX_OF.items() if of == index]
                    drafts = [draft for entity in entities for draft in await drafts_of(indexer, entity)]
                    assert found_by(access, drafts) == opened


async def test_every_type_has_a_document_that_one_person_finds_and_another_does_not(
    world, indexer_sessions,  # noqa: F811
):
    """Without one, the comparison above would pass for a type whatever its rule says."""
    accesses = [(await person_author(user)).access for user in world.users.values()]
    alike = []
    async with indexer_sessions() as db:
        for entity in INDEX_OF:
            drafts = await drafts_of(db, entity)
            found = [found_by(access, drafts) for access in accesses]
            if set.union(*found) == set.intersection(*found):
                alike.append(entity)

    assert alike == []


def test_every_index_is_compared_with_its_page():
    assert set(PAGES) == set(INDEXES) == set(INDEX_OF.values())
