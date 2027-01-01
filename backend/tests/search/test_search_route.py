"""GET /api/search against the pinned Meilisearch, with hand-made documents: what a person finds, in which order and on
which page, and that a failure, a refusal and a log line give away nothing. test_search_access.py checks every role
against what its pages open."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from auth_helpers import signed_in
from conftest import owner_session
from indexer_helpers import live_indexes
from sqlalchemy import text

from app.core.config import get_settings
from app.search import router
from app.search.client import Meili
from app.search.indexes import INDEX_OF

TEN = datetime(2027, 1, 1, 10, tzinfo=UTC)
AT_TEN = int(TEN.timestamp())
STAGING = UUID("00000000-0000-0000-0000-000000000001")
PRODUCTION = UUID("00000000-0000-0000-0000-000000000002")
WORD = "zebracanary"  # searched, and never to be seen again
MESSAGE = "okapicanary"  # in what Meilisearch says about a failure


@pytest.fixture
async def live(meili_master):
    """The seven live indexes, empty, and a client that may write in them."""
    async with live_indexes(meili_master) as meili:
        yield meili


@pytest.fixture
async def owner(api, clock):
    async with signed_in(api, clock, "olive@example.com", platform_role="owner") as (_, browser):
        yield browser


@pytest.fixture
async def person(api, clock):
    """Somebody without a role in any group."""
    async with signed_in(api, clock, "pat@example.com") as (_, browser):
        yield browser


@pytest.fixture
async def asks(api):
    """Puts a Meilisearch of the test's own behind the route: each search goes to the handler given."""
    made: list[Meili] = []
    overrides = api._transport.app.dependency_overrides

    def use(handler: Callable) -> None:
        made.append(Meili("http://meili", "key", transport=httpx.MockTransport(handler)))
        overrides[router.search_client] = lambda: made[-1]

    yield use
    overrides.clear()
    for meili in made:
        await meili.close()


def document(type_: str, id_: str, title: str, **fields) -> dict:
    return {"id": id_, "type": type_, "title": title, "readers": ["everyone"], "group_ids": [], "updated_at": AT_TEN,
            **fields}


async def fill(live: Meili, *documents: dict) -> None:
    for index in {INDEX_OF[one["type"]] for one in documents}:
        await live.wait(await live.write(index, [one for one in documents if INDEX_OF[one["type"]] == index]))


async def search(browser, q: str, **params) -> dict:
    answer = await browser.get("/api/search", params={"q": q, **params})
    assert answer.status_code == 200, answer.text
    return answer.json()


async def found(browser, q: str, **params) -> list[str]:
    return [item["id"] for item in (await search(browser, q, **params))["items"]]


def empty() -> dict:
    return {"hits": [], "facetsByIndex": {}}


async def test_a_search_needs_a_session(api):
    assert (await api.get("/api/search", params={"q": "web"})).status_code == 401


async def test_a_person_finds_what_is_for_everyone_with_its_match_marked(live, person):
    details = {"kind": "runbook", "tags": ["linux"], "servers": ["web-01"]}
    await fill(live, document("kb_entry", "1", "Disk full on web-01", body="Remove the old logs", **details))
    assert await search(person, "disk") == {
        "items": [{
            "type": "kb_entry",
            "id": "1",
            "title": [{"text": "Disk", "match": True}, {"text": " full on web-01", "match": False}],
            "excerpt": None,
            "details": details,
            "updated_at": "2027-01-01T10:00:00Z",
        }],
        "total": 1,
        "counts": {"kb_entry": 1},
        "page": 1,
        "limit": 20,
    }


async def test_what_is_for_the_owner_is_found_by_an_owner_only(live, owner, person):
    await fill(live, document("server", "1", "web-01", readers=["owner"]))
    assert await found(owner, "web") == ["1"]
    nothing = await search(person, "web")
    assert (nothing["items"], nothing["total"], nothing["counts"]) == ([], 0, {})


async def test_the_server_and_its_entry_come_before_the_events_that_name_it(live, owner):
    await fill(
        live,
        document("server", "server", "web-01"),
        document("kb_entry", "entry", "Disk full on web-01"),
        *(document("audit_event", f"event-{n}", "server.changed web-01") for n in range(30)),
    )
    answer = await search(owner, "web-01")
    assert {item["id"] for item in answer["items"][:2]} == {"server", "entry"}
    assert answer["counts"] == {"server": 1, "kb_entry": 1, "audit_event": 30}


async def test_the_pages_hold_every_result_once_and_the_same_counts(live, owner):
    await fill(
        live,
        *(document("server", f"server-{n}", f"web-{n:02}") for n in range(25)),
        *(document("audit_event", f"event-{n}", "server.changed web") for n in range(20)),
    )
    pages = [await search(owner, "web", page=page) for page in (1, 2, 3)]
    assert [len(page["items"]) for page in pages] == [20, 20, 5]
    assert len({item["id"] for page in pages for item in page["items"]}) == 45
    for number, page in enumerate(pages, start=1):
        assert (page["total"], page["counts"]) == (45, {"server": 25, "audit_event": 20})
        assert (page["page"], page["limit"]) == (number, 20)


@pytest.mark.parametrize(
    ("narrowing", "ids"),
    [
        ({}, {"early", "ten", "late"}),
        ({"type": "server"}, {"early", "ten"}),
        ({"type": ["server_group", "kb_entry"]}, {"late"}),
        ({"group": str(STAGING)}, {"early", "late"}),
        ({"tag": "disk"}, {"ten", "late"}),
        ({"since": TEN.isoformat()}, {"ten", "late"}),
        ({"until": TEN.isoformat()}, {"early"}),
        ({"type": "server", "group": str(PRODUCTION), "tag": "disk"}, {"ten"}),
    ],
    ids=["nothing", "a type", "two types", "a group", "a tag", "since", "until leaves out its own second", "three"],
)
async def test_each_filter_narrows_the_results(live, person, narrowing, ids):
    await fill(
        live,
        document("server", "early", "web-01", group_ids=[str(STAGING)], tags=["linux"], updated_at=AT_TEN - 1),
        document("server", "ten", "web-02", group_ids=[str(PRODUCTION)], tags=["disk"]),
        document("kb_entry", "late", "web", group_ids=[str(STAGING)], tags=["disk"], updated_at=AT_TEN + 1),
    )
    assert set(await found(person, "web", **narrowing)) == ids


async def test_with_no_index_left_meilisearch_is_not_asked(asks, person):
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=empty())

    asks(handler)
    assert await search(person, "web", type="secret", page=2, limit=10) == {
        "items": [], "total": 0, "counts": {}, "page": 2, "limit": 10,
    }
    assert asked == []
    await search(person, "web")
    assert len(asked) == 1


def no_answer(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(MESSAGE)


def refusing(status: int, code: str) -> Callable:
    """Meilisearch's own errors quote what was asked."""
    return lambda request: httpx.Response(status, json={"code": code, "message": f"{MESSAGE} {WORD}"})


async def slow(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(30)
    return httpx.Response(200, json=empty())


def assert_unavailable(answer: httpx.Response, caplog, code: str) -> None:
    assert (answer.status_code, answer.json()) == (503, {"detail": "search_unavailable"})
    [record] = [one for one in caplog.records if one.name == "app.search.router"]
    assert record.getMessage() == f"Meilisearch did not answer a search: {code}"
    assert WORD not in caplog.text
    assert MESSAGE not in caplog.text


@pytest.mark.parametrize(
    ("handler", "code"),
    [
        (no_answer, "unreachable"),
        (refusing(500, "internal"), "http_500"),
        (refusing(403, "invalid_api_key"), "invalid_api_key"),
        (refusing(404, "index_not_found"), "index_not_found"),
        (refusing(400, "invalid_search_filter"), "invalid_search_filter"),
        (slow, "timeout"),
    ],
    ids=["no answer", "a server error", "a refused key", "a missing index", "a refused filter", "too slow"],
)
async def test_a_failure_answers_503_and_logs_its_code_alone(asks, person, monkeypatch, caplog, handler, code):
    monkeypatch.setattr(router, "SECONDS", 0.1)
    asks(handler)
    answer = await person.get("/api/search", params={"q": WORD})
    assert_unavailable(answer, caplog, code)


@pytest.mark.parametrize("missing", ["meili_url", "meili_key"])
async def test_without_meilisearchs_settings_a_search_is_unavailable(person, monkeypatch, caplog, missing):
    settings = get_settings().model_copy(update={missing: None})
    monkeypatch.setattr(router, "get_settings", lambda: settings)
    answer = await person.get("/api/search", params={"q": WORD})
    assert_unavailable(answer, caplog, "not_configured")


@pytest.mark.parametrize(
    "wrong",
    [
        {"q": WORD * 20},
        {"type": WORD},
        {"group": WORD},
        {"tag": WORD.upper()},
        {"since": WORD},
        {"until": WORD},
        {"page": WORD},
        {"limit": WORD},
        {"page": "987654321"},
        {"limit": "987654321"},
    ],
    ids=lambda wrong: " ".join(f"{name}={value[:12]}" for name, value in wrong.items()),
)
async def test_a_refused_parameter_is_not_repeated(person, wrong):
    answer = await person.get("/api/search", params={"q": "gazellecanary", **wrong})
    assert answer.status_code == 422
    for value in ("gazellecanary", *wrong.values()):
        assert value.lower() not in answer.text.lower()
    assert WORD not in answer.text.lower()


async def test_a_search_needs_a_text(person):
    assert (await person.get("/api/search")).status_code == 422


async def test_a_search_leaves_no_event(live, owner):
    async def events() -> int:
        async with owner_session() as session:
            return await session.scalar(text("SELECT count(*) FROM audit_log"))

    await fill(live, document("server", "1", "web-01"))
    before = await events()
    assert await found(owner, "web") == ["1"]
    assert await events() == before


async def test_no_database_connection_is_held_while_meilisearch_works(asks, person):
    held = []

    async def handler(request: httpx.Request) -> httpx.Response:
        async with owner_session() as session:
            held.append(await session.scalar(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND usename = 'megooitadmin_api' AND state = 'idle in transaction'"
            )))
        return httpx.Response(200, json=empty())

    asks(handler)
    await search(person, "web")
    assert held == [0]


async def test_the_app_makes_one_client_and_closes_it_when_it_stops(live, api, person):
    app = api._transport.app
    async with app.router.lifespan_context(app):
        await search(person, "web")
        meili = app.state.meili
        await search(person, "web")
        assert app.state.meili is meili
        assert not meili._http.is_closed
    assert meili._http.is_closed
