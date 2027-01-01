"""One search over several indexes, against the pinned Meilisearch. These tests prove what the design of /api/search
takes from the documentation or could not find there: marked text, counts, weights, paging and errors."""

import os

import pytest
from indexer_helpers import live_indexes

from app.search.client import Meili, MeiliError, MeiliRefused
from app.search.keys import SEARCH, value

BEFORE, AFTER = "<<", ">>"
MINE = 'readers = "me"'


@pytest.fixture
async def meili(meili_master):
    """Two small indexes, `things` and `events`, empty and with their settings."""
    for name in ("things", "events"):
        await meili_master.wait(await meili_master.create_index(name))
        await meili_master.wait(await meili_master.set_settings(name, {
            "searchableAttributes": ["title", "tags", "body"],
            "filterableAttributes": ["type", "readers"],
        }))
    return meili_master


def thing(id_: str, title: str, **fields) -> dict:
    return {"id": id_, "type": "thing", "title": title, "readers": ["me"], **fields}


async def fill(meili: Meili, name: str, *documents: dict) -> None:
    await meili.wait(await meili.write(name, list(documents)))


def query(index: str, q: str, **options) -> dict:
    return {"indexUid": index, "q": q, "filter": [MINE], **options}


def marked(index: str, q: str, **options) -> dict:
    return query(index, q, highlightPreTag=BEFORE, highlightPostTag=AFTER, **options)


async def federated(meili: Meili, *queries: dict, **federation) -> dict:
    return await meili.multi_search({"federation": federation, "queries": list(queries)})


async def test_federated_results_carry_the_marked_text(meili):
    await fill(meili, "things", thing("1", "Disk full on web-01"))
    answer = await federated(meili, marked("things", "disk", attributesToHighlight=["title"]))
    assert [hit["_formatted"]["title"] for hit in answer["hits"]] == ["<<Disk>> full on web-01"]


async def test_a_field_that_is_marked_need_not_be_retrieved(meili):
    await fill(meili, "things", thing("1", "Runbook", body="Clean the disk first", tags=["disk", "linux"]))
    answer = await federated(meili, marked(
        "things", "disk", attributesToRetrieve=["id", "title"], attributesToHighlight=["title", "body", "tags"]))
    [hit] = answer["hits"]
    assert hit["_formatted"]["body"] == "Clean the <<disk>> first"
    assert hit["_formatted"]["tags"] == ["<<disk>>", "linux"]
    assert {name for name in hit if not name.startswith("_")} == {"id", "title"}


async def test_a_cropped_field_keeps_its_match(meili):
    words = ["filler"] * 500
    words[250] = "needle"
    await fill(meili, "things", thing("1", "Long", body=" ".join(words)))
    answer = await federated(meili, marked(
        "things", "needle", attributesToRetrieve=["id"], attributesToHighlight=["body"], attributesToCrop=["body"],
        cropLength=35))
    body = answer["hits"][0]["_formatted"]["body"]
    assert "<<needle>>" in body
    assert len(body.split()) <= 36


async def test_the_counts_of_each_type_respect_the_filter_and_not_the_page(meili):
    both = [thing(f"both-{n}", "disk full") for n in range(3)]
    one_word = [thing(f"one-{n}", "disk replaced", type="other") for n in range(4)]
    hidden = [thing(f"hidden-{n}", "disk full", type=type_, readers=["you"])
              for n, type_ in enumerate(("thing", "other", "secret"))]
    # Meilisearch leaves out words from the end only, so a document that lacks the first word is not found.
    last_word = thing("last", "backup full", type="last")
    await fill(meili, "things", *both, *one_word, last_word, *hidden)
    for limit in (1, 20):
        answer = await federated(
            meili, query("things", "disk full"), limit=limit, offset=0, facetsByIndex={"things": ["type"]})
        assert len(answer["hits"]) == min(limit, 7)
        assert answer["facetsByIndex"]["things"]["distribution"]["type"] == {"thing": 3, "other": 4}


async def test_a_weight_moves_an_index_down(meili):
    await fill(meili, "things", thing("thing", "web-01"))
    await fill(meili, "events", thing("event", "web-01"))

    async def order(things: float, events: float) -> list[str]:
        answer = await federated(
            meili,
            query("things", "web-01", federationOptions={"weight": things}),
            query("events", "web-01", federationOptions={"weight": events}),
        )
        return [hit["id"] for hit in answer["hits"]]

    assert await order(things=1.0, events=0.5) == ["thing", "event"]
    assert await order(things=0.5, events=1.0) == ["event", "thing"]


async def test_paging_reaches_result_1000(meili):
    await fill(meili, "things", *(thing(str(n), "web") for n in range(1100)))
    answer = await federated(meili, query("things", "web"), offset=980, limit=20)
    assert len({hit["id"] for hit in answer["hits"]}) == 20


async def test_one_missing_index_fails_the_whole_search(meili):
    await fill(meili, "things", thing("1", "web-01"))
    with pytest.raises(MeiliError) as error:
        await federated(meili, query("things", "web"), query("missing", "web"))
    assert error.value.code == "index_not_found"


async def test_a_filter_by_a_field_that_may_not_be_filtered_is_refused(meili):
    with pytest.raises(MeiliRefused) as error:
        await federated(meili, query("things", "web") | {"filter": [MINE, 'tags = "disk"']})
    assert error.value.code == "invalid_search_filter"


async def test_the_search_key_may_search_federated(meili_master):
    async with live_indexes(meili_master) as indexer:
        for name in ("servers", "audit"):
            await indexer.wait(await indexer.write(name, [{"id": name, "title": "web-01", "readers": ["me"]}]))
    searcher = Meili(os.environ["TEST_MEILI_URL"], value(os.environ["TEST_MEILI_MASTER_KEY"], SEARCH))
    try:
        answer = await federated(searcher, query("servers", "web"), query("audit", "web"))
    finally:
        await searcher.close()
    assert {hit["id"] for hit in answer["hits"]} == {"servers", "audit"}
