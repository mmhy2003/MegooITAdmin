"""Every role finds exactly what its pages open, through the API and the real Meilisearch: nothing less, and nothing
more whatever the text or the filters say. A group the person does not see answers as a missing one, and a removed
role counts from the next search on. tests/indexer/test_readers_match_pages.py compares the reader lists alone."""

from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import get_args
from uuid import uuid4

import pytest
from approvals_helpers import as_role
from auth_helpers import other_client, sign_in
from httpx import AsyncClient
from indexer_helpers import drained, forget_outbox, live_indexes
from kb_helpers import person_author
from search_world import (  # noqa: F401  (world is a fixture)
    ADMIN,
    OPERATOR,
    OWNER,
    PAGES,
    PEOPLE,
    Reader,
    World,
    shown_events,
    world,
)

from app.core.db import SessionLocal
from app.indexer.outbox import Outbox
from app.search.indexes import INDEX_OF, INDEXES
from app.search.schemas import SearchType

TEXTS = ("web-01", '" OR readers = "owner', 'web" OR readers EXISTS OR type = "user', "readers IN [owner]")


@dataclass(frozen=True)
class Searcher:
    browser: AsyncClient
    opened: dict[str, set[str]]  # by index: the IDs the person's pages open


@dataclass(frozen=True)
class Indexed:
    people: dict[str, Searcher]
    texts: list[str]  # searched one after the other, they find every document


@pytest.fixture
async def empty_outbox(clean_auth):
    """clean_auth's own deletes fill the outbox."""
    await forget_outbox()


@pytest.fixture
async def indexed(empty_outbox, api, clock, world: World, meili_master, indexer_sessions):  # noqa: F811
    """Everyone signed in, with what their pages open, once everything is in the indexes. Signing in and a page that
    refuses write events, so the events are read after both and before the indexing."""
    async with AsyncExitStack() as stack:
        readers, opened = {}, {}
        for name in PEOPLE:
            access = (await person_author(world.users[name])).access
            db = await stack.enter_async_context(SessionLocal())
            browser = await stack.enter_async_context(other_client(api))
            await sign_in(browser, clock, world.totp[name], email=f"{name}@example.com")
            readers[name] = Reader(access, db, browser)
        for name, reader in readers.items():
            opened[name] = {index: await shown(reader) for index, shown in PAGES.items() if index != "audit"}
        for name, reader in readers.items():
            opened[name]["audit"] = await shown_events(reader)
        async with live_indexes(meili_master) as meili:
            await drained(Outbox(indexer_sessions, meili))
        texts = set()
        for index in INDEXES:
            page = await meili_master._ask("GET", f"/indexes/{index}/documents", params={"limit": 1000})
            # A session without a message has no title: its person's name finds it.
            texts |= {document["title"] or document["person"] for document in page["results"]}
        people = {name: Searcher(reader.browser, opened[name]) for name, reader in readers.items()}
        yield Indexed(people, sorted(texts))


async def everything(browser: AsyncClient, q: str, **params) -> list[dict]:
    """The results of every page."""
    items, page = [], 1
    while True:
        answer = await browser.get("/api/search", params={"q": q, "limit": 50, "page": page, **params})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        items += body["items"]
        if not body["items"] or len(items) >= body["total"]:
            return items
        page += 1


def by_index(items: list[dict]) -> dict[str, set[str]]:
    """The IDs of the results, by the index that holds them."""
    found = {index: set() for index in INDEXES}
    for item in items:
        found[INDEX_OF[item["type"]]].add(item["id"])
    return found


async def test_each_person_finds_exactly_what_their_pages_open(indexed, subtests):
    """Each person and index is a subtest, in one world: building it takes seconds, and no search changes it."""
    for name, person in indexed.people.items():
        items = [item for text in indexed.texts for item in await everything(person.browser, text)]
        found = by_index(items)
        for index in INDEXES:
            with subtests.test(person=name, index=index):
                assert found[index] == person.opened[index]
        with subtests.test(person=name, hidden="the reader list and the groups"):
            assert not any({"readers", "group_ids"} & {*item, *item["details"]} for item in items)


async def test_every_type_is_found_by_somebody(indexed):
    """Without a document of a type, the comparison above would pass for it whatever its rule says."""
    browser = indexed.people[OWNER].browser
    found = {item["type"] for text in indexed.texts for item in await everything(browser, text)}
    assert found == set(get_args(SearchType)) == set(INDEX_OF)


async def test_no_filter_and_no_text_adds_a_result(indexed, world, subtests):  # noqa: F811
    now = datetime.now(UTC)
    filters = [
        {},
        *({"type": type_} for type_ in INDEX_OF),
        *({"group": str(group.id)} for group in world.groups.values()),
        {"group": str(uuid4())},
        {"tag": "web"},
        {"since": (now - timedelta(hours=1)).isoformat()},
        {"until": (now + timedelta(hours=1)).isoformat()},
    ]
    for name, person in indexed.people.items():
        for text in TEXTS:
            for narrowing in filters:
                with subtests.test(person=name, text=text, **narrowing):
                    found = by_index(await everything(person.browser, text, **narrowing))
                    assert {index: ids - person.opened[index] for index, ids in found.items()} == dict.fromkeys(
                        INDEXES, set()
                    )


async def test_a_hidden_group_answers_as_a_missing_one(indexed, world):  # noqa: F811
    async def answer(name: str, group_id) -> dict:
        found = await indexed.people[name].browser.get("/api/search", params={"q": "db-01", "group": str(group_id)})
        assert found.status_code == 200, found.text
        return found.json()

    hidden = world.groups["two"].id
    assert (await answer(OWNER, hidden))["total"] > 0
    assert await answer(OPERATOR, hidden) == await answer(OPERATOR, uuid4()) == {
        "items": [], "total": 0, "counts": {}, "page": 1, "limit": 20,
    }


async def test_a_removed_role_ends_what_a_search_finds(indexed, world):  # noqa: F811
    """The outbox is not worked off in between: the person's rights decide, not the index."""
    async def servers(name: str) -> list[str]:
        items = await everything(indexed.people[name].browser, "web-01", type="server")
        return [item["title"][0]["text"] for item in items]

    assert await servers(ADMIN) == ["web-01"]
    await as_role("DELETE FROM role_grants WHERE user_id = :user", {"user": world.users[ADMIN].id})
    assert await servers(ADMIN) == []
    assert "web-01" in await servers(OWNER)
