"""The service's reads: the entries a person may read, the list's filters and pages, an entry and its versions, the
stale rule, who may manage an entry, and the review queue of the groups a person manages."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from auth_helpers import add_grant, make_group, make_server, make_user
from fastapi import HTTPException
from kb_helpers import SEEN, agent_author, draft, make_summary, monitored, person_author, save_as
from sqlalchemy import delete, event, select

from app.core.db import SessionLocal, engine
from app.inventory.models import Server
from app.kb import facts, service
from app.kb import stale as stale_rule
from app.kb.models import KbEntry
from app.kb.service import EntryFilters
from app.kb.stale import facts_out_of_date


@pytest.fixture
async def world(vault_door, clock):
    """Groups A and B with a server each (A has two), an Owner, an Auditor, an Admin and an Operator of A, and an
    Admin of B, each as an author with their access."""
    a = await make_group("kb group a")
    b = await make_group("kb group b")
    web = await make_server(a.id, "web-1")
    db1 = await make_server(a.id, "db-1")
    far = await make_server(b.id, "far-1")
    people = {}
    for key, name, platform_role in [
        ("owner", "Olive Owner", "owner"),
        ("auditor", "Aud Auditor", "auditor"),
        ("admin_a", "Ada Admin", None),
        ("operator_a", "Otto Operator", None),
        ("admin_b", "Bea Admin", None),
    ]:
        user, _ = await make_user(email=f"{key}@example.com", name=name, platform_role=platform_role)
        people[key] = user
    await add_grant(people["admin_a"].id, a.id, "admin")
    await add_grant(people["operator_a"].id, a.id, "operator")
    await add_grant(people["admin_b"].id, b.id, "admin")
    authors = {key: await person_author(user) for key, user in people.items()}
    return {"a": a.id, "b": b.id, "web": web.id, "db": db1.id, "far": far.id, "people": people, "authors": authors}


def access(world, key):
    return world["authors"][key].access


async def create(author, group_id, type="runbook", **over):
    return (await save_as(author, service.create, group_id, type, draft(**over))).entry


async def as_agent(world, key, group_id, type="resolution", **over):
    """An entry written by an agent session of the person."""
    return await create(await agent_author(world["people"][key]), group_id, type, **over)


async def verify(world, key, entry):
    async with SessionLocal() as db:
        verified = await service.verify(db, world["authors"][key], entry.id, entry.current_version)
        await db.commit()
        return verified


async def listed(world, key, page=1, **filters):
    async with SessionLocal() as db:
        return await service.list_entries(db, access(world, key), EntryFilters(**filters), page)


async def titles(world, key, **filters):
    return [item.title for item in (await listed(world, key, **filters)).items]


async def refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        await call
    return raised.value


def test_facts_are_out_of_date_after_more_than_three_days():
    at = datetime(2026, 12, 30, tzinfo=UTC)

    assert not facts_out_of_date(at, at + timedelta(days=3))
    assert facts_out_of_date(at, at + timedelta(days=3, seconds=1))


async def test_an_entry_is_stale_180_days_after_its_last_verification(world, clock):
    verified = await create(world["authors"]["admin_a"], world["a"])
    unreviewed = await as_agent(world, "admin_a", world["a"])
    verified_at = verified.last_verified_at

    assert not service.is_stale(verified, verified_at + timedelta(days=180))
    assert service.is_stale(verified, verified_at + timedelta(days=180, seconds=1))
    assert not service.is_stale(unreviewed, verified_at + timedelta(days=1000))


async def test_the_stale_rule_is_the_same_in_a_query(world, clock):
    verified = await create(world["authors"]["admin_a"], world["a"])
    await as_agent(world, "admin_a", world["a"])
    last_fresh = verified.last_verified_at + timedelta(days=180)

    async with SessionLocal() as db:
        for now, fresh, old in (
            (last_fresh, [verified.id], []),
            (last_fresh + timedelta(seconds=1), [], [verified.id]),
        ):
            assert list(await db.scalars(select(KbEntry.id).where(stale_rule.fresh(now)))) == fresh
            assert list(await db.scalars(select(KbEntry.id).where(stale_rule.stale(now)))) == old


async def test_the_list_holds_only_what_the_person_may_read(world):
    await create(world["authors"]["admin_a"], world["a"], title="Entry of A")
    await create(world["authors"]["admin_b"], world["b"], title="Entry of B")
    await create(world["authors"]["owner"], None, title="Platform entry")

    assert set(await titles(world, "admin_a")) == {"Entry of A", "Platform entry"}
    assert set(await titles(world, "operator_a")) == {"Entry of A", "Platform entry"}
    assert set(await titles(world, "admin_b")) == {"Entry of B", "Platform entry"}
    everything = {"Entry of A", "Entry of B", "Platform entry"}
    assert set(await titles(world, "auditor")) == everything
    assert set(await titles(world, "owner")) == everything


async def test_the_list_filters(world, clock):
    admin = world["authors"]["admin_a"]
    old = await create(admin, world["a"], title="Old runbook", tags=["backup"])
    clock.advance(days=181)
    nginx = await create(admin, world["a"], "resolution", title="Nginx will not start", tags=["nginx"])
    clock.advance(minutes=1)
    profile = await create(
        admin, world["a"], "server_profile", title="db-1 profile", tags=["postgres"], server_ids=[world["db"]]
    )
    clock.advance(minutes=1)
    agents = await as_agent(
        world, "admin_a", world["a"], title="Disk full on web-1", tags=["disk"], server_ids=[world["web"]]
    )
    clock.advance(minutes=1)
    elsewhere = await create(world["authors"]["admin_b"], world["b"], title="Far away", tags=["nginx"])

    # Newest updated first.
    assert await titles(world, "owner") == [elsewhere.title, agents.title, profile.title, nginx.title, old.title]
    assert await titles(world, "owner", q="NGINX") == [nginx.title, elsewhere.title]  # a title counts double
    assert await titles(world, "owner", q="postgr") == [profile.title]
    assert await titles(world, "owner", q="50%") == []
    assert await titles(world, "owner", type="server_profile") == [profile.title]
    assert await titles(world, "owner", state="unreviewed") == [agents.title]
    assert await titles(world, "owner", state="stale") == [old.title]
    assert await titles(world, "owner", state="verified") == [elsewhere.title, profile.title, nginx.title, old.title]
    assert await titles(world, "owner", group=world["b"]) == [elsewhere.title]
    assert await titles(world, "owner", server=world["db"]) == [profile.title]
    assert await titles(world, "owner", server=world["web"]) == [agents.title]
    assert await titles(world, "owner", tag="nginx") == [elsewhere.title, nginx.title]
    assert await titles(world, "owner", tag="NGINX") == [elsewhere.title, nginx.title]
    assert await titles(world, "owner", group=world["a"], tag="nginx") == [nginx.title]
    # Filters never widen what the person may read.
    assert await titles(world, "admin_a", group=world["b"]) == []

    for n in range(96):
        clock.advance(seconds=1)
        await create(admin, world["a"], title=f"Bulk {n}")
    first = await listed(world, "owner")
    assert (len(first.items), first.has_more) == (100, True)
    assert first.items[0].title == "Bulk 95"
    second = await listed(world, "owner", page=2)
    assert ([item.title for item in second.items], second.has_more) == ([old.title], False)


async def test_an_entry_answers_its_group_servers_author_and_verification(world, clock):
    created = await as_agent(world, "operator_a", world["a"], title="Disk full", server_ids=[world["web"], world["db"]])
    clock.advance(minutes=5)
    await verify(world, "admin_a", created)

    async with SessionLocal() as db:
        read = await service.read_entry(db, access(world, "operator_a"), created.id)

    assert (read.id, read.group_id, read.group_name, read.type) == (created.id, world["a"], "kb group a", "resolution")
    assert [(s.id, s.name) for s in read.servers] == [(world["db"], "db-1"), (world["web"], "web-1")]
    assert (read.author_type, read.author_name, read.current_version) == ("agent", "probe", 1)
    assert (read.state, read.stale, read.can_manage) == ("verified", False, False)
    assert (read.last_verified.at, read.last_verified.by_name, read.last_verified.version) == (
        clock.now,
        "Ada Admin",
        1,
    )
    assert read.body == "Port 80 was taken."
    assert (read.redacted, read.masked) == (0, 0)


async def test_can_manage_follows_the_role(world):
    a = world["a"]
    assert service.can_manage(access(world, "admin_a"), a)
    assert service.can_manage(access(world, "owner"), a)
    assert not service.can_manage(access(world, "operator_a"), a)
    assert not service.can_manage(access(world, "auditor"), a)
    assert not service.can_manage(access(world, "admin_b"), a)
    assert service.can_manage(access(world, "owner"), None)
    for key in ("admin_a", "operator_a", "auditor", "admin_b"):
        assert not service.can_manage(access(world, key), None)

    await create(world["authors"]["admin_a"], a, title="Entry of A")
    await create(world["authors"]["owner"], None, title="Platform entry")
    manage = {item.title: item.can_manage for item in (await listed(world, "admin_a")).items}
    assert manage == {"Entry of A": True, "Platform entry": False}


async def test_reading_an_entry_of_an_unseen_group_is_not_found(world):
    created = await create(world["authors"]["admin_a"], world["a"])
    async with SessionLocal() as db:
        for call in (
            service.read_entry(db, access(world, "admin_b"), created.id),
            service.read_entry(db, access(world, "owner"), uuid4()),
            service.list_versions(db, access(world, "admin_b"), created.id),
            service.read_version(db, access(world, "admin_b"), created.id, 1),
            service.read_version(db, access(world, "admin_a"), created.id, 2),
        ):
            error = await refused(call)
            assert (error.status_code, error.detail) == (404, "not_found")
        platform = await create(world["authors"]["owner"], None)
        assert (await service.read_entry(db, access(world, "admin_b"), platform.id)).id == platform.id


async def test_a_summary_is_read_by_its_person_owners_and_auditors(world):
    a, b = world["a"], world["b"]
    # The Operator's session touched both groups; the Admins manage one each.
    summary = await make_summary(
        world["people"]["operator_a"], [a, b], title="Disk full", server_ids=[world["web"], world["far"]]
    )
    await create(world["authors"]["admin_a"], a, title="Entry of A")

    for key in ("operator_a", "owner", "auditor"):
        assert set(await titles(world, key)) == {"Disk full", "Entry of A"}
        assert await titles(world, key, q="disk") == ["Disk full"]
        async with SessionLocal() as db:
            read = await service.read_entry(db, access(world, key), summary.id)
            [listed_version] = await service.list_versions(db, access(world, key), summary.id)
            first = await service.read_version(db, access(world, key), summary.id, 1)
        assert (read.type, read.state, read.author_type) == ("interaction_summary", "platform", "platform")
        assert (read.group_id, read.last_verified, read.can_manage) == (None, None, key == "owner")
        assert [server.name for server in read.servers] == ["far-1", "web-1"]
        assert (listed_version.number, first.body) == (1, "Port 80 was taken.")

    assert await titles(world, "admin_a") == ["Entry of A"]
    assert await titles(world, "admin_a", q="disk") == []
    assert await titles(world, "admin_a", type="interaction_summary") == []
    assert await titles(world, "admin_a", server=world["web"]) == []
    assert await titles(world, "admin_b") == []
    for key in ("admin_a", "admin_b"):
        async with SessionLocal() as db:
            for call in (
                service.read_entry(db, access(world, key), summary.id),
                service.list_versions(db, access(world, key), summary.id),
                service.read_version(db, access(world, key), summary.id, 1),
            ):
                error = await refused(call)
                assert (error.status_code, error.detail) == (404, "not_found")


async def test_versions_are_listed_newest_first_with_their_state(world, clock):
    created = await as_agent(world, "admin_a", world["a"], server_ids=[world["web"]])
    clock.advance(minutes=5)
    await save_as(
        world["authors"]["admin_a"],
        service.change,
        created.id,
        draft(title="Port 80 taken", body="Stop apache first.", server_ids=[world["web"]]),
        1,
    )
    async with SessionLocal() as db:
        await db.execute(delete(Server).where(Server.id == world["web"]))
        await db.commit()

    async with SessionLocal() as db:
        versions = await service.list_versions(db, access(world, "operator_a"), created.id)

    assert [v.number for v in versions] == [2, 1]
    second, first = versions
    assert (second.title, second.author_type, second.author_name) == ("Port 80 taken", "human", "Ada Admin")
    assert (second.verified_at, second.verified_by_name, second.created_at) == (clock.now, "Ada Admin", clock.now)
    assert (first.author_type, first.verified_at, first.verified_by_name) == ("agent", None, None)
    # A server deleted since keeps its name and has no ID to link to.
    assert [(s.id, s.name) for s in first.servers] == [(None, "web-1")]


async def test_a_version_is_read_with_its_body(world, clock):
    created = await create(world["authors"]["admin_a"], world["a"], body="First text.")
    await save_as(world["authors"]["admin_a"], service.change, created.id, draft(body="Second text."), 1)

    async with SessionLocal() as db:
        first = await service.read_version(db, access(world, "auditor"), created.id, 1)
        second = await service.read_version(db, access(world, "auditor"), created.id, 2)

    assert (first.number, first.body, first.title) == (1, "First text.", created.title)
    assert (second.number, second.body) == (2, "Second text.")


async def test_the_review_queue(world, clock):
    a, b = world["a"], world["b"]
    stale = await create(world["authors"]["admin_a"], a, title="Stale runbook of A")
    old_summary = await make_summary(world["people"]["admin_a"], [a], title="Old summary of A")
    clock.advance(minutes=1)
    stale_platform = await create(world["authors"]["owner"], None, title="Stale platform runbook")
    clock.advance(days=181)
    await create(world["authors"]["admin_a"], a, title="Fresh runbook of A")
    first = await as_agent(world, "admin_a", a, title="Unreviewed of A")
    clock.advance(minutes=1)
    second = await as_agent(world, "operator_a", a, title="Second unreviewed of A")
    summary = await make_summary(world["people"]["admin_a"], [a], title="Summary of A")
    clock.advance(minutes=1)
    await as_agent(world, "admin_b", b, title="Unreviewed of B")
    clock.advance(minutes=1)
    platform = await as_agent(world, "owner", None, title="Unreviewed platform entry")

    async with SessionLocal() as db:
        of_a = await service.review_queue(db, access(world, "admin_a"))
        of_owner = await service.review_queue(db, access(world, "owner"))
        of_operator = await service.review_queue(db, access(world, "operator_a"))
        of_auditor = await service.review_queue(db, access(world, "auditor"))

    assert [e.title for e in of_a.unreviewed] == [second.title, first.title]
    assert [e.title for e in of_a.stale] == [stale.title]
    assert all(e.can_manage for e in of_a.unreviewed + of_a.stale)
    assert of_a.stale[0].stale
    assert [e.title for e in of_owner.unreviewed] == [platform.title, "Unreviewed of B", second.title, first.title]
    assert [e.title for e in of_owner.stale] == [stale.title, stale_platform.title]
    # A summary never waits for a review, whoever asks.
    for queue in (of_a, of_owner):
        assert not {old_summary.id, summary.id} & {e.id for e in queue.unreviewed + queue.stale}
    assert (of_operator.unreviewed, of_operator.stale) == ([], [])
    assert (of_auditor.unreviewed, of_auditor.stale) == ([], [])


@contextmanager
def queries():
    """The statements the app's engine runs inside the block."""
    ran: list[str] = []

    def keep(connection, cursor, statement, *_):
        ran.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", keep)
    try:
        yield ran
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", keep)


async def test_the_list_flags_old_facts_with_one_query_for_them_all(world, clock):
    await monitored(world["a"], "app-1")
    await facts.run_pass()
    clock.now = SEEN + timedelta(days=4)
    with queries() as of_one:
        [profile] = (await listed(world, "owner")).items
    await monitored(world["a"], "app-2")
    await facts.run_pass()
    for n in range(3):
        await create(world["authors"]["admin_a"], world["a"], title=f"Runbook {n}")

    with queries() as of_five:
        flags = {item.title: item.facts_out_of_date for item in (await listed(world, "owner")).items}

    assert profile.facts_out_of_date
    assert flags == {"app-1": True, "app-2": True, "Runbook 0": False, "Runbook 1": False, "Runbook 2": False}
    assert len(of_one) == len(of_five)
    assert len([query for query in of_five if "kb_facts" in query]) == 1


async def test_a_profile_never_shows_the_facts_of_a_server_it_let_go(world, clock):
    """They stay on the old entry until the next pass, also when it is another server's profile now."""
    app = await monitored(world["a"], "app-1")
    admin = world["authors"]["admin_a"]
    profile = await create(admin, world["a"], "server_profile", server_ids=[app.id])
    await facts.run_pass()
    clock.now = SEEN + timedelta(days=4)

    async def shown() -> tuple[bool, bool]:
        async with SessionLocal() as db:
            read = await service.read_entry(db, access(world, "admin_a"), profile.id)
        return read.facts is not None, read.facts_out_of_date

    assert await shown() == (True, True)
    await save_as(admin, service.change, profile.id, draft(server_ids=[world["db"]]), 1)
    assert await shown() == (False, False)
    await save_as(admin, service.change, profile.id, draft(), 2)
    assert await shown() == (False, False)
