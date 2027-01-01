"""Meilisearch's answer becomes results. The answers here are written by hand, in the shape that test_federation.py
proves against the pinned Meilisearch."""

from datetime import UTC, datetime
from typing import get_args

import pytest

from app.kb.terms import Piece
from app.search.indexes import INDEX_OF
from app.search.results import DETAILS, Marks, answer_of, cut, fresh_marks, nothing, pieces_of
from app.search.schemas import SearchIn, SearchType

MARKS = Marks("<m>", "</m>")
ASKED = SearchIn(q="web")
TEN = 1798797600  # 2027-01-01T10:00:00Z


def plain(text: str) -> Piece:
    return Piece(text, False)


def match(text: str) -> Piece:
    return Piece(text, True)


def text_of(pieces: list[Piece]) -> str:
    return "".join(piece.text for piece in pieces)


def found(type_: str = "server", formatted: dict | None = None, **fields) -> dict:
    """One item of Meilisearch's answer: `formatted` holds its texts with the marks."""
    return {
        "id": "1", "type": type_, "title": "web-01", "updated_at": TEN, **fields,
        "_formatted": {"id": "1", "type": type_, "title": "web-01", "updated_at": str(TEN), **(formatted or {})},
        "_federation": {"indexUid": INDEX_OF[type_], "queriesPosition": 0, "weightedRankingScore": 0.9},
    }


def answer(*items: dict, counts: dict[str, dict[str, int]] | None = None) -> dict:
    """Meilisearch's answer with these items, and with the counts of each index by type."""
    return {
        "hits": list(items), "processingTimeMs": 1, "limit": 20, "offset": 0, "estimatedTotalHits": len(items),
        "facetsByIndex": {
            name: {"distribution": {"type": types}, "stats": {}} for name, types in (counts or {}).items()
        },
    }


def result(type_: str = "server", formatted: dict | None = None, **fields) -> dict:
    """The one result of an answer with one item, as the route gives it."""
    [item] = answer_of(answer(found(type_, formatted, **fields)), ASKED, MARKS).model_dump()["items"]
    return item


def keys_of(value: object) -> set[str]:
    """Every key at any depth."""
    if isinstance(value, dict):
        return set(value).union(*(keys_of(inner) for inner in value.values()))
    if isinstance(value, list):
        return set().union(*(keys_of(inner) for inner in value))
    return set()


def test_every_type_of_document_has_its_details():
    assert set(DETAILS) == set(INDEX_OF) == set(get_args(SearchType))


@pytest.mark.parametrize(("text", "pieces"), [
    ("Disk full", [plain("Disk full")]),
    ("<m>Disk</m> full", [match("Disk"), plain(" full")]),
    ("The <m>disk</m> is full", [plain("The "), match("disk"), plain(" is full")]),
    ("A full <m>disk</m>", [plain("A full "), match("disk")]),
    ("<m>disk</m> <m>full</m>", [match("disk"), plain(" "), match("full")]),
    ("on <m>web</m>-<m>01</m> now", [plain("on "), match("web-01"), plain(" now")]),
    ("<m>10</m>.<m>0</m>.<m>0</m>.<m>5</m>", [match("10.0.0.5")]),
    ("<m>web</m><m>01</m>", [match("web01")]),
    ("<m>web</m>, <m>db</m>", [match("web"), plain(", "), match("db")]),
    ("-<m>web</m>", [plain("-"), match("web")]),
    ("", []),
])
def test_marked_text_becomes_pieces(text, pieces):
    assert pieces_of(text, MARKS) == pieces


def test_text_that_looks_like_a_mark_stays_text():
    marks, others = fresh_marks(), fresh_marks()
    text = f"<b>bold</b> {others.before}web{others.after} </m>"
    assert pieces_of(text, marks) == [plain(text)]
    assert pieces_of(f"{text}{marks.before}web{marks.after}", marks) == [plain(text), match("web")]


def test_the_marks_are_new_for_each_request():
    marks = [fresh_marks() for _ in range(20)]
    assert len({one.before for one in marks} | {one.after for one in marks}) == 40


@pytest.mark.parametrize("before", [0, 30, 1000])
def test_a_long_text_is_cut_around_its_first_match(before):
    pieces = cut([plain("a" * before), match("disk"), plain("b" * 1000), match("late")])
    assert match("disk") in pieces
    assert match("late") not in pieces
    text = text_of(pieces)
    assert text.endswith("…")
    assert text.startswith("…") == (before == 1000)
    assert len(text.strip("…")) == 240


def test_a_long_text_without_a_match_keeps_its_start():
    assert cut([plain("a" * 1000)]) == [plain("a" * 240), plain("…")]


@pytest.mark.parametrize("pieces", [
    [plain("The "), match("disk"), plain(" is full")],
    [plain("a" * 240)],
    [],
])
def test_a_short_text_is_not_cut(pieces):
    assert cut(pieces) == pieces


def test_an_excerpt_is_on_one_line():
    assert cut([plain("First\n\n"), match("disk"), plain("\r\n\tthen  the rest")]) == [
        plain("First "), match("disk"), plain(" then the rest")]


def test_the_title_comes_as_pieces():
    assert result(formatted={"title": "Disk full on <m>web</m>-<m>01</m>"})["title"] == [
        {"text": "Disk full on ", "match": False}, {"text": "web-01", "match": True}]


def test_the_excerpt_is_the_first_searched_field_with_a_match():
    # An entry is searched by title, tags, servers, kind and body, in this order.
    formatted = {
        "title": "<m>web</m>", "body": "the <m>web</m>", "kind": "runbook", "servers": ["db-01", "<m>web</m>-02"],
        "tags": ["linux"],
    }
    assert result("kb_entry", formatted)["excerpt"] == {
        "field": "servers", "pieces": [{"text": "web", "match": True}, {"text": "-02", "match": False}]}


def test_the_excerpt_of_a_list_is_its_first_item_with_a_match():
    formatted = {"tags": ["linux", "<m>web</m>-a", "<m>web</m>-b"]}
    assert result(formatted=formatted)["excerpt"] == {
        "field": "tags", "pieces": [{"text": "web", "match": True}, {"text": "-a", "match": False}]}


def test_the_excerpt_of_a_long_text_is_cut():
    excerpt = result("kb_entry", {"body": "a" * 1000 + "<m>web</m>" + "b" * 1000})["excerpt"]
    assert excerpt["field"] == "body"
    assert {"text": "web", "match": True} in excerpt["pieces"]
    assert sum(len(piece["text"]) for piece in excerpt["pieces"]) == 242


def test_there_is_no_excerpt_when_only_the_title_matches():
    assert result(formatted={"title": "<m>web</m>-01", "tags": ["linux"], "address": "10.0.0.5"})["excerpt"] is None


def test_a_match_in_a_field_that_is_not_searched_is_no_excerpt():
    assert result(formatted={"readers": ["<m>web</m>"]})["excerpt"] is None


@pytest.mark.parametrize(("type_", "details"), [
    ("server", {"address": "10.0.0.5", "os": "linux", "role": "web", "group": "Production", "tags": ["disk"]}),
    ("server_group", {"description": "All of production"}),
    ("kb_entry", {"kind": "runbook", "tags": ["disk"], "servers": ["web-01"]}),
    ("agent_session", {"person": "Olivia", "servers": ["web-01"]}),
    ("remote_session", {"person": "Olivia", "servers": ["web-01"], "account": "root"}),
    ("proposal", {"state": "pending", "servers": ["web-01"]}),
    ("secret", {"kind": "password", "env_var": "DB_PASSWORD"}),
    ("user", {"email": "olivia@example.com", "role": ["admin"], "disabled": False}),
    ("audit_event", {"actor": "Olivia", "action": "server.create", "result": "success"}),
])
def test_a_result_gives_the_listed_details_only(type_, details):
    hidden = {"readers": ["platform"], "group_ids": ["g"], "body": "the whole text"}
    item = result(type_, {**details, **hidden}, **details, **hidden)
    assert (item["type"], item["id"]) == (type_, "1")
    assert item["details"] == details
    assert keys_of(item).isdisjoint(hidden)


def test_a_detail_the_document_lacks_is_none():
    assert result("secret", kind="password")["details"] == {"kind": "password", "env_var": None}


def test_the_time_is_in_utc():
    found_one = answer_of(answer(found()), ASKED, MARKS)
    assert found_one.items[0].updated_at == datetime(2027, 1, 1, 10, tzinfo=UTC)
    assert '"updated_at":"2027-01-01T10:00:00Z"' in found_one.model_dump_json()


def test_the_counts_add_up_the_indexes_without_zeros():
    counts = {
        "servers": {"server": 3, "server_group": 0}, "sessions": {"agent_session": 2, "remote_session": 1}, "audit": {}}
    got = answer_of(answer(found(), counts=counts), SearchIn(q="web", page=2, limit=10), MARKS)
    assert got.counts == {"server": 3, "agent_session": 2, "remote_session": 1}
    assert got.total == 6
    assert (got.page, got.limit) == (2, 10)


def test_nothing_is_an_empty_answer_with_the_asked_page():
    assert nothing(SearchIn(q="web", page=3, limit=5)).model_dump() == {
        "items": [], "total": 0, "counts": {}, "page": 3, "limit": 5}
