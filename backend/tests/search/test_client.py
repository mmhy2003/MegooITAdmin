"""The client of Meilisearch, against the pinned image. The first tests prove what the design takes from
Meilisearch's documentation: a key's value, swaps that are all or none, and the creation time that follows a swap."""

import hashlib
import hmac
import os
import uuid

import httpx
import pytest

from app.search.client import (
    Meili,
    MeiliError,
    MeiliForbidden,
    MeiliMissing,
    MeiliRefused,
    MeiliUnavailable,
    TaskFailed,
)

SWAP_ACTIONS = ["indexes.swap", "tasks.get", "indexes.get"]


@pytest.fixture
async def make_key(meili_master: Meili):
    """Creates a key with these actions on these indexes and returns what Meilisearch answers. Removed afterwards."""
    made: list[str] = []

    async def make(actions: list[str], indexes: list[str]) -> dict:
        uid = str(uuid.uuid4())
        answer = await meili_master.create_key({"uid": uid, "actions": actions, "indexes": indexes, "expiresAt": None})
        made.append(uid)
        return answer

    yield make
    for uid in made:
        await meili_master.delete_key(uid)


@pytest.fixture
async def as_key():
    """A client with another key than the master key."""
    clients: list[Meili] = []

    def client(value: str) -> Meili:
        clients.append(Meili(os.environ["TEST_MEILI_URL"], value))
        return clients[-1]

    yield client
    for made in clients:
        await made.close()


async def fill(meili: Meili, *names: str) -> None:
    """Gives each index one document, whose title is the index's name at the time."""
    for name in names:
        await meili.wait(await meili.write(name, [{"id": "1", "title": name}]))


async def title_in(meili: Meili, name: str) -> str:
    return (await meili.search(name, ""))["hits"][0]["title"]


def expected_value(uid: str) -> str:
    return hmac.new(os.environ["TEST_MEILI_MASTER_KEY"].encode(), uid.encode(), hashlib.sha256).hexdigest()


async def test_a_keys_value_is_the_hmac_of_its_id_under_the_master_key(meili_master, make_key, as_key):
    await fill(meili_master, "one")
    key = await make_key(["search"], ["one"])
    assert key["key"] == expected_value(key["uid"])
    assert (await meili_master.key(key["uid"]))["key"] == key["key"]
    # The value worked out here opens Meilisearch, for nothing but the key's own right.
    reader = as_key(expected_value(key["uid"]))
    assert await title_in(reader, "one") == "one"
    with pytest.raises(MeiliForbidden):
        await reader.write("one", [{"id": "2"}])


async def test_an_unknown_key_is_none(meili_master):
    assert await meili_master.key(str(uuid.uuid4())) is None


async def test_one_request_swaps_two_pairs(meili_master):
    await fill(meili_master, "one", "one_next", "two", "two_next")
    await meili_master.wait(await meili_master.swap([("one", "one_next"), ("two", "two_next")]))
    titles = {name: await title_in(meili_master, name) for name in ("one", "one_next", "two", "two_next")}
    assert titles == {"one": "one_next", "one_next": "one", "two": "two_next", "two_next": "two"}


async def test_a_swap_with_a_missing_index_changes_no_pair(meili_master):
    await fill(meili_master, "one", "one_next", "two")
    with pytest.raises(TaskFailed) as error:
        await meili_master.wait(await meili_master.swap([("one", "one_next"), ("two", "two_next")]))
    assert error.value.code == "index_not_found"
    assert await title_in(meili_master, "one") == "one"
    assert await title_in(meili_master, "one_next") == "one_next"
    assert await title_in(meili_master, "two") == "two"
    assert await meili_master.index("two_next") is None


async def test_the_creation_time_follows_a_swap(meili_master):
    await fill(meili_master, "one", "one_next")
    live, beside = await meili_master.index("one"), await meili_master.index("one_next")
    assert live["createdAt"] != beside["createdAt"]
    await meili_master.wait(await meili_master.swap([("one", "one_next")]))
    assert (await meili_master.index("one"))["createdAt"] == beside["createdAt"]
    assert (await meili_master.index("one_next"))["createdAt"] == live["createdAt"]


async def test_a_key_of_named_indexes_may_swap_them_and_no_other(meili_master, make_key, as_key):
    await fill(meili_master, "one", "one_next", "other")
    key = await make_key(SWAP_ACTIONS, ["one", "one_next"])
    swapper = as_key(key["key"])
    beside = await swapper.index("one_next")
    await meili_master.wait(await swapper.swap([("one", "one_next")]))
    assert await title_in(meili_master, "one") == "one_next"
    assert (await swapper.index("one"))["createdAt"] == beside["createdAt"]
    with pytest.raises(MeiliForbidden):
        await swapper.swap([("one", "other")])
    assert await title_in(meili_master, "one") == "one_next"
    assert await title_in(meili_master, "other") == "other"


async def test_a_key_of_named_indexes_does_not_see_the_task_of_its_swap(meili_master, make_key, as_key):
    # Meilisearch shows the task of a swap only to a key of every index, even when the key may swap both. The tasks of
    # its writes it does see. So the indexer learns that a swap is done from the live indexes' creation times.
    await fill(meili_master, "one", "one_next")
    key = await make_key([*SWAP_ACTIONS, "documents.add"], ["one", "one_next"])
    swapper = as_key(key["key"])
    swap = await swapper.swap([("one", "one_next")])
    await meili_master.wait(swap)
    with pytest.raises(MeiliMissing) as error:
        await swapper.wait(swap)
    assert error.value.code == "task_not_found"
    await swapper.wait(await swapper.write("one", [{"id": "2"}]))


async def test_a_missing_index_is_created_by_a_write(meili_master):
    # A write never says that the index was missing: it makes one, without the settings from code.
    assert await meili_master.index("one") is None
    await fill(meili_master, "one")
    assert (await meili_master.index("one"))["primaryKey"] == "id"
    assert await meili_master.count("one") == 1


async def test_documents_are_written_found_and_deleted(meili_master):
    await meili_master.wait(await meili_master.create_index("one"))
    await meili_master.wait(await meili_master.set_settings("one", {"filterableAttributes": ["group"]}))
    documents = [{"id": str(n), "title": f"server {n}", "group": "a" if n < 3 else "b"} for n in range(1, 6)]
    await meili_master.wait(await meili_master.write("one", documents))
    assert await meili_master.count("one") == 5
    found = await meili_master.search("one", "server", filter='group = "a"')
    assert {hit["id"] for hit in found["hits"]} == {"1", "2"}
    await meili_master.wait(await meili_master.delete("one", ["1", "missing"]))
    await meili_master.wait(await meili_master.delete_where("one", 'group = "b"'))
    assert [hit["id"] for hit in (await meili_master.search("one", ""))["hits"]] == ["2"]


async def test_a_failed_task_raises_its_code_and_nothing_of_the_document(meili_master):
    # Meilisearch checks _geo only where it may be filtered or sorted by.
    await meili_master.wait(await meili_master.create_index("one"))
    await meili_master.wait(await meili_master.set_settings("one", {"filterableAttributes": ["_geo"]}))
    document = {"id": "canary-id", "title": "canary-title", "_geo": "bad"}
    with pytest.raises(TaskFailed) as error:
        await meili_master.wait(await meili_master.write("one", [document]))
    assert error.value.code == "invalid_document_geo_field"
    assert error.value.args == ("invalid_document_geo_field",)
    assert "canary" not in repr(error.value)


def answering(handler) -> Meili:
    return Meili("http://meili.test", "a-key", transport=httpx.MockTransport(handler))


async def test_no_answer_a_403_a_404_and_a_400_raise_their_own_errors():
    def no_answer(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("canary-address", request=request)

    def error(status: int, code: str):
        return lambda _: httpx.Response(status, json={"code": code, "message": "canary-message"})

    cases = [
        (no_answer, MeiliUnavailable, "unreachable"),
        (error(401, "missing_authorization_header"), MeiliForbidden, "missing_authorization_header"),
        (error(403, "invalid_api_key"), MeiliForbidden, "invalid_api_key"),
        (error(404, "index_not_found"), MeiliMissing, "index_not_found"),
        (error(400, "invalid_search_filter"), MeiliRefused, "invalid_search_filter"),
        (error(500, "internal"), MeiliUnavailable, "http_500"),
        (lambda _: httpx.Response(400, text="canary-page"), MeiliRefused, "http_400"),
    ]
    for handler, kind, code in cases:
        meili = answering(handler)
        with pytest.raises(MeiliError) as raised:
            await meili.search("one", "canary-words")
        assert type(raised.value) is kind
        assert raised.value.code == code
        assert raised.value.args == (code,)
        assert raised.value.__cause__ is None
        await meili.close()


async def test_a_task_that_does_not_end_in_time_is_unavailable():
    meili = answering(lambda _: httpx.Response(200, json={"status": "processing"}))
    with pytest.raises(MeiliUnavailable) as error:
        await meili.wait(1, timeout=0.1)
    assert error.value.code == "task_timeout"
    await meili.close()
