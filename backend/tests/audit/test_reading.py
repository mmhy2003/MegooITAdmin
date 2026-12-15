from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from audit_helpers import as_reader, put_event
from fastapi import HTTPException
from sqlalchemy import select

from app.access.permissions import PlatformRole
from app.audit import Actor, AuditEvent, Person, Target
from app.audit.reading import Filters, decode_cursor, encode_cursor, one, page, scope, window
from app.core.db import SessionLocal

ME, OTHER = uuid4(), uuid4()
GROUP_A, GROUP_B = uuid4(), uuid4()


async def put_events() -> dict[str, int]:
    """One event of each kind a scope tells apart, by name: their seqs."""
    other = Actor.human(OTHER, "Bob")
    rows = {
        "mine": await put_event(actor=Actor.human(ME, "Me")),
        "for_me": await put_event(actor=Actor.agent(uuid4(), "ops", "gpt"), on_behalf_of=Person(id=str(ME), name="Me")),
        "context_a": await put_event(actor=other, context={"server_group_id": str(GROUP_A)}),
        "target_a": await put_event(actor=other, target=Target(type="server_group", id=str(GROUP_A), name="A")),
        "context_b": await put_event(actor=other, context={"server_group_id": str(GROUP_B)}),
        "target_b": await put_event(actor=other, target=Target(type="server_group", id=str(GROUP_B), name="B")),
        "groupless": await put_event(actor=other),
        # An agent whose session ID happens to be the reader's ID is not the reader.
        "agent_as_me": await put_event(actor=Actor.agent(ME, "ops", "gpt")),
    }
    return {name: row.seq for name, row in rows.items()}


async def seen_by(access) -> set[int]:
    async with SessionLocal() as session:
        return set((await session.execute(select(AuditEvent.seq).where(scope(access)))).scalars())


def named(seqs: dict[str, int], *names: str) -> set[int]:
    return {seqs[name] for name in names}


@pytest.mark.usefixtures("empty_audit_log")
@pytest.mark.parametrize("role", [PlatformRole.OWNER, PlatformRole.AUDITOR])
async def test_a_platform_role_sees_every_event(role):
    seqs = await put_events()
    assert await seen_by(as_reader(ME, role)) == set(seqs.values())


@pytest.mark.usefixtures("empty_audit_log")
async def test_an_admin_sees_their_groups_and_their_own_activity():
    seqs = await put_events()
    assert await seen_by(as_reader(ME, groups={GROUP_A: "admin"})) == named(
        seqs, "mine", "for_me", "context_a", "target_a"
    )


@pytest.mark.usefixtures("empty_audit_log")
async def test_an_operator_sees_only_their_own_activity():
    seqs = await put_events()
    assert await seen_by(as_reader(ME, groups={GROUP_A: "operator"})) == named(seqs, "mine", "for_me")


@pytest.mark.usefixtures("empty_audit_log")
async def test_an_admin_of_one_group_and_operator_of_another_sees_the_first_and_their_own():
    seqs = await put_events()
    assert await seen_by(as_reader(ME, groups={GROUP_A: "admin", GROUP_B: "operator"})) == named(
        seqs, "mine", "for_me", "context_a", "target_a"
    )


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_person_without_a_role_sees_only_their_own_activity():
    seqs = await put_events()
    assert await seen_by(as_reader(ME)) == named(seqs, "mine", "for_me")


@pytest.mark.usefixtures("empty_audit_log")
async def test_pages_cover_every_event_once_newest_first_even_under_equal_times():
    start = datetime.now(UTC) - timedelta(hours=3)
    shared = start + timedelta(minutes=45)
    times = [start + timedelta(minutes=i) for i in range(45)] + [shared] * 30
    times += [shared + timedelta(minutes=i + 1) for i in range(45)]
    for time in times:
        await put_event(time=time)
    owner = as_reader(ME, PlatformRole.OWNER)
    seen, before, sizes = [], None, []
    async with SessionLocal() as session:
        while True:
            events, before = await page(session, owner, Filters(), limit=50, before=before)
            sizes.append(len(events))
            seen += [(event.time, event.seq) for event in events]
            if before is None:
                break
    assert sizes == [50, 50, 20]
    assert [seq for _, seq in seen] == list(range(120, 0, -1))
    assert seen == sorted(seen, reverse=True)


@pytest.mark.usefixtures("empty_audit_log")
async def test_a_page_keeps_to_the_scope_and_the_window():
    now = datetime.now(UTC)
    old = await put_event(time=now - timedelta(days=8), actor=Actor.human(ME, "Me"))
    recent = await put_event(time=now - timedelta(minutes=30), actor=Actor.human(ME, "Me"))
    await put_event(time=now - timedelta(minutes=20), actor=Actor.human(OTHER, "Bob"))
    async with SessionLocal() as session:
        week, _ = await page(session, as_reader(ME, groups={GROUP_A: "admin"}), Filters(), now=now)
        custom, _ = await page(
            session,
            as_reader(OTHER, PlatformRole.AUDITOR),
            Filters(range="custom", since=now - timedelta(days=9), until=now - timedelta(minutes=25)),
            now=now,
        )
    assert [event.seq for event in week] == [recent.seq]
    assert [event.seq for event in custom] == [recent.seq, old.seq]


def test_a_cursor_reads_back_what_it_was_given():
    time = datetime(2026, 12, 14, 9, 30, 1, 123000, tzinfo=UTC)
    assert decode_cursor(encode_cursor(time, 42)) == (time, 42)


@pytest.mark.parametrize("text", ["", "nonsense", "bm90IGEgY3Vyc29y", "MjAyNi0xMi0xNHxhYmM="])
def test_a_bad_cursor_is_refused(text):
    with pytest.raises(HTTPException) as caught:
        decode_cursor(text)
    assert (caught.value.status_code, caught.value.detail) == (422, "bad_cursor")


@pytest.mark.usefixtures("empty_audit_log")
async def test_one_answers_a_hidden_event_like_a_missing_one():
    seqs = await put_events()
    reader = as_reader(ME, groups={GROUP_A: "admin"})
    async with SessionLocal() as session:
        assert (await one(session, reader, seqs["context_a"])).seq == seqs["context_a"]
        for seq in (seqs["context_b"], 10_000):
            with pytest.raises(HTTPException) as caught:
                await one(session, reader, seq)
            assert (caught.value.status_code, caught.value.detail) == (404, "not_found")


NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def test_a_relative_range_counts_back_from_now():
    assert window(Filters(range="1h"), NOW) == (NOW - timedelta(hours=1), None)
    assert window(Filters(), NOW) == (NOW - timedelta(days=7), None)


def test_today_and_custom_take_their_bounds():
    since, until = NOW - timedelta(hours=12), NOW
    assert window(Filters(range="today", since=since, until=until), NOW) == (since, until)
    assert window(Filters(range="custom", since=since, until=until), NOW) == (since, until)


@pytest.mark.parametrize(
    "filters",
    [
        Filters(range="today"),
        Filters(range="today", until=NOW),
        Filters(range="custom", since=NOW),
        Filters(range="custom", since=NOW, until=NOW - timedelta(seconds=1)),
    ],
)
def test_a_range_without_its_bounds_or_backwards_is_refused(filters):
    with pytest.raises(HTTPException) as caught:
        window(filters, NOW)
    assert (caught.value.status_code, caught.value.detail) == (422, "bad_range")


def test_filters_refuse_unknown_fields():
    with pytest.raises(ValueError):
        Filters(nope=1)
