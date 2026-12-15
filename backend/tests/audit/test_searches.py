from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from starlette.requests import Request
from valkey.asyncio import from_url

from app.audit import AuditEvent, searches, writer
from app.audit.actions import AUDIT_SEARCHED
from app.audit.searches import fingerprint, record_search
from app.core.db import SessionLocal
from app.core.valkey import valkey_client

pytestmark = pytest.mark.usefixtures("empty_audit_log")

TOKEN = "ghp_" + "a1B2c3D4e5" * 3 + "f6G7h8"
WEEK = {"range": "7d", "actor": None}


@dataclass
class Reader:
    id: UUID
    name: str


@pytest.fixture
def reader() -> Reader:
    # A new person per test, so no test meets another's Valkey keys.
    return Reader(uuid4(), "Ann Auditor")


def request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/api/audit/events", "headers": [], "client": None})


async def search(user: Reader, filters: dict, q: str | None = None, *, kind: str = "events", rows: int = 3) -> None:
    async with SessionLocal() as session:
        await record_search(session, request(), user, kind, filters, q, rows)
        await session.commit()


async def searched() -> list[AuditEvent]:
    async with SessionLocal() as session:
        query = select(AuditEvent).where(AuditEvent.action == AUDIT_SEARCHED).order_by(AuditEvent.seq)
        return list((await session.scalars(query)).all())


async def test_the_first_read_records_one_event_with_the_search(reader):
    await search(reader, WEEK, "disk full", rows=7)

    [event] = await searched()
    assert event.actor_id == str(reader.id)
    assert event.actor_name == "Ann Auditor"
    assert event.result_detail == {
        "kind": "events",
        "filters": WEEK,
        "q": "disk full",
        "rows": 7,
        "fingerprint": fingerprint("events", WEEK, "disk full"),
    }


async def test_an_identical_read_records_nothing_and_another_filter_records_again(reader):
    await search(reader, WEEK)
    await search(reader, dict(WEEK))
    await search(reader, {**WEEK, "actor": "bob"})

    assert [e.result_detail["filters"]["actor"] for e in await searched()] == [None, "bob"]


async def test_another_person_with_the_same_search_is_recorded_too(reader):
    await search(reader, WEEK)
    await search(Reader(uuid4(), "Bob"), WEEK)

    assert len(await searched()) == 2


async def test_a_read_with_only_another_cursor_records_nothing(reader):
    await search(reader, WEEK)
    await search(reader, {**WEEK, "before": "abc"})
    await search(reader, {**WEEK, "page": 2})

    [event] = await searched()
    assert "before" not in event.result_detail["filters"]


async def test_a_cursor_read_without_its_first_page_records_once(reader):
    await search(reader, {**WEEK, "before": "abc"})
    await search(reader, {**WEEK, "before": "def"})

    [event] = await searched()
    assert event.result_detail["filters"] == WEEK


async def test_the_search_text_is_stored_masked(reader):
    await search(reader, WEEK, f"token {TOKEN} leaked")

    [event] = await searched()
    assert event.result_detail["q"] == "token [SECRET-LIKE] leaked"
    assert TOKEN not in str(event.result_detail)


@pytest.mark.parametrize("range_", ["1h", "7d"])
async def test_a_relative_range_has_the_same_fingerprint_at_two_instants(reader, range_):
    earlier = {"range": range_, "since": "2026-12-14T10:00:00Z", "until": "2026-12-14T11:00:00Z"}
    later = {"range": range_, "since": "2026-12-14T10:05:00Z", "until": "2026-12-14T11:05:00Z"}

    await search(reader, earlier)
    await search(reader, later)

    [event] = await searched()
    assert event.result_detail["filters"] == {"range": range_}


async def test_a_custom_range_at_other_times_is_another_search(reader):
    await search(reader, {"range": "custom", "since": "2026-12-01T00:00:00Z", "until": "2026-12-02T00:00:00Z"})
    await search(reader, {"range": "custom", "since": "2026-12-03T00:00:00Z", "until": "2026-12-04T00:00:00Z"})

    assert len(await searched()) == 2


def test_the_fingerprint_depends_on_the_kind_the_filters_and_the_text_but_not_their_order():
    assert fingerprint("events", {"a": 1, "b": 2}, "x") == fingerprint("events", {"b": 2, "a": 1}, "x")
    assert fingerprint("events", WEEK, None) != fingerprint("approvals", WEEK, None)
    assert fingerprint("events", WEEK, None) != fingerprint("events", WEEK, "x")
    assert len(fingerprint("events", WEEK, None)) == 64


async def test_with_valkey_unreachable_every_read_records(reader, monkeypatch):
    monkeypatch.setattr(searches, "valkey_client", lambda: from_url("valkey://127.0.0.1:1/0"))

    await search(reader, WEEK)
    await search(reader, WEEK)

    assert len(await searched()) == 2


async def test_a_busy_chain_answers_503_and_forgets_the_search(reader, monkeypatch):
    monkeypatch.setattr(writer, "LOCK_TIMEOUT", "100ms")
    async with SessionLocal() as holder, SessionLocal() as session:
        await holder.execute(text("SELECT seq FROM audit_chain_head WHERE id = 1 FOR UPDATE"))
        try:
            with pytest.raises(HTTPException) as caught:
                await record_search(session, request(), reader, "events", WEEK, None, 0)
        finally:
            await session.rollback()
            await holder.rollback()

    assert (caught.value.status_code, caught.value.detail) == (503, "audit_busy")
    client = valkey_client()
    try:
        assert await client.keys(f"audit:searched:{reader.id}:*") == []
    finally:
        await client.aclose()
    # The next read of the same search is recorded, since the busy one was not.
    await search(reader, WEEK)
    assert len(await searched()) == 1


async def keys_of(reader: Reader) -> list:
    client = valkey_client()
    try:
        return await client.keys(f"audit:searched:{reader.id}:*")
    finally:
        await client.aclose()


async def test_a_failed_record_forgets_the_search(reader, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(searches, "record", broken)
    async with SessionLocal() as session:
        with pytest.raises(RuntimeError):
            await record_search(session, request(), reader, "events", WEEK, None, 0)

    assert await keys_of(reader) == []


async def test_a_search_whose_transaction_rolls_back_is_forgotten_and_recorded_on_the_next_read(reader):
    async with SessionLocal() as session:
        await record_search(session, request(), reader, "events", WEEK, None, 0)
        await session.rollback()  # the commit failed: the request's session rolls back
    await searches.forgotten()

    assert await keys_of(reader) == []
    await search(reader, WEEK)
    assert len(await searched()) == 1


async def test_a_committed_search_is_remembered(reader):
    await search(reader, WEEK)
    await searches.forgotten()

    assert len(await keys_of(reader)) == 1
