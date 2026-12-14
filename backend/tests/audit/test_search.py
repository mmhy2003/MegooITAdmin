from uuid import uuid4

import pytest
from audit_helpers import as_reader, put_event
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql

from app.access.permissions import PlatformRole
from app.audit import AuditEvent, Target
from app.audit.reading import Filters, page
from app.audit.search import escape, search_condition, words
from app.core.db import SessionLocal

AUDITOR = as_reader(uuid4(), PlatformRole.AUDITOR)


async def put_texts() -> dict[str, int]:
    """Events whose searchable text tells the cases apart, by name: their seqs."""
    rows = {
        "postgres": await put_event(target=Target(type="server", name="postgres-01")),
        "logs": await put_event(result_detail={"cmd": "tail /var/log/syslog"}),
        "disk": await put_event(reason="disk full on web-02"),
        "web": await put_event(reason="restarted web-02 after deploy"),
        "percent": await put_event(reason="usage at 100% now"),
        "underscore": await put_event(reason="the pg_dump job"),
        "plain": await put_event(reason="usage at 1000 now, pgXdump job"),
        "change": await put_event(change={"before": {"mode": "maintenance"}}),
    }
    return {name: row.seq for name, row in rows.items()}


async def found(q: str) -> set[int]:
    async with SessionLocal() as session:
        events, _ = await page(session, AUDITOR, Filters(q=q))
    return {event.seq for event in events}


@pytest.mark.usefixtures("empty_audit_log")
async def test_part_of_a_word_finds_the_event():
    seqs = await put_texts()
    assert await found("TGRE") == {seqs["postgres"]}


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_path_finds_the_event_that_holds_it():
    seqs = await put_texts()
    assert await found("/var/log") == {seqs["logs"]}


@pytest.mark.usefixtures("empty_audit_log")
async def test_several_words_must_all_be_found():
    seqs = await put_texts()
    assert await found("web-02") == {seqs["disk"], seqs["web"]}
    assert await found("web-02 DISK") == {seqs["disk"]}


@pytest.mark.usefixtures("empty_audit_log")
async def test_percent_and_underscore_are_matched_as_themselves():
    seqs = await put_texts()
    assert await found("100%") == {seqs["percent"]}
    assert await found("pg_dump") == {seqs["underscore"]}


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_json_value_is_found_and_a_json_key_is_not():
    seqs = await put_texts()
    assert await found("maintenance") == {seqs["change"]}
    assert await found("before") == set()


def test_a_backslash_is_escaped_too():
    assert escape(r"a\b%c_d") == r"a\\b\%c\_d"


@pytest.mark.parametrize("q", ["df -h", "ok"])
def test_a_word_of_fewer_than_three_letters_is_refused(q):
    with pytest.raises(HTTPException) as caught:
        words(q)
    assert (caught.value.status_code, caught.value.detail) == (422, "search_too_short")


@pytest.mark.parametrize("q", [" ".join(["word"] * 9), "x" * 201])
def test_a_search_of_more_than_eight_words_or_200_characters_is_refused(q):
    with pytest.raises(HTTPException) as caught:
        words(q)
    assert (caught.value.status_code, caught.value.detail) == (422, "search_too_long")


def test_eight_words_of_three_letters_are_accepted():
    assert words("  one two  six ten abc def ghi jkl ") == ["one", "two", "six", "ten", "abc", "def", "ghi", "jkl"]


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_search_is_served_by_the_search_index():
    await put_texts()
    query = select(AuditEvent.seq).where(search_condition("postgres web"))
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    async with SessionLocal() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join((await session.execute(text(f"EXPLAIN {sql}"))).scalars())
    assert "audit_log_search_idx" in plan
