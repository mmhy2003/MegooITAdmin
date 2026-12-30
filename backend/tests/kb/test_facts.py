"""The facts' loop: every monitored Linux server has a profile whose facts the platform keeps fresh from the stored
checks, beside the notes and without a new version. Facts are redacted before they are stored, and only when they
changed."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from approvals_helpers import as_role
from auth_helpers import add_grant, events, make_group, make_server, make_user
from conftest import owner_session
from executor_helpers import stored_secret
from kb_helpers import draft, entry_server_ids, person_author, save_as
from sqlalchemy import func, select
from vault_door_helpers import refusing_door

from app.checks.models import Container, ServerCheck
from app.core.db import SessionLocal
from app.inventory.models import Server, ServerStatus
from app.kb import facts, loops, service
from app.kb.actions import KB_ENTRY_CREATED, KB_ENTRY_FACTS_CHANGED
from app.kb.models import KbEntry, KbFacts, KbVersion
from app.vault.door import VaultDoor, use_door

GIB = 1024**3
SEEN = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
SYSTEM = {
    "os": "Debian GNU/Linux 12 (bookworm)",
    "kernel": "6.8.0-149-generic",
    "cpus": 4,
    "memory_bytes": 16 * GIB,
    "disks": [{"mount": "/", "size_bytes": 100 * GIB}],
    "ports": [22, 443],
}
SYSTEM_LABELS = ["OS", "Kernel", "CPUs", "Memory", "Disks", "Listening TCP ports"]
KEY = "correct-horse-battery"
TOKEN = "ghp_" + "aB3dE6gH9jK2" * 3  # a token's shape, and nobody's


@pytest.fixture
async def world(vault_door):
    """A group with a monitored server, and its Admin."""
    group = await make_group("web")
    ada, _ = await make_user(email="ada@example.com", name="Ada Admin", platform_role=None)
    await add_grant(ada.id, group.id, "admin")
    return {"group": group.id, "web": await monitored(group.id, "web-01"), "ada": ada}


async def monitored(group_id: UUID, name: str, *, os: str = "linux", state: str = "reachable") -> Server:
    """A server the collector has a status and a good `system` check of."""
    server = await make_server(group_id, name, os=os)
    reason = {"reachable": None, "unreachable": "unreachable", "not_monitored": "host_key_not_pinned"}[state]
    async with owner_session() as db:
        db.add(ServerStatus(server_id=server.id, state=state, reason=reason))
        await db.commit()
    await checked(server.id)
    return server


async def checked(server_id: UUID, at: datetime = SEEN, **over: Any) -> None:
    """The server's `system` check answered at `at`. `over` replaces fields of what it told."""
    async with owner_session() as db:
        await db.merge(
            ServerCheck(
                server_id=server_id, kind="system", status="ok", checked_at=at, data=SYSTEM | over, data_at=at
            )
        )
        await db.commit()


async def runs(server_id: UUID, name: str, image: str = "nginx:1.27") -> None:
    """The collector found this container on the server."""
    async with owner_session() as db:
        found = {"compose_project": None, "compose_service": None, "state": "running", "status": "Up 3 hours"}
        db.add(
            Container(
                server_id=server_id, runtime="docker", container_id=name, name=name, image=image, first_seen_at=SEEN,
                last_seen_at=SEEN, **found,
            )
        )
        await db.commit()


async def profile_of(server_id: UUID) -> KbEntry | None:
    async with SessionLocal() as db:
        return await db.scalar(select(KbEntry).where(KbEntry.profile_server_id == server_id))


async def facts_of(server_id: UUID) -> KbFacts | None:
    async with SessionLocal() as db:
        return await db.scalar(select(KbFacts).where(KbFacts.server_id == server_id))


async def versions_of(entry_id: UUID) -> list[KbVersion]:
    async with SessionLocal() as db:
        return list(await db.scalars(select(KbVersion).where(KbVersion.entry_id == entry_id)))


async def finds(entry_id: UUID, word: str) -> bool:
    """Whether the entry's search vector holds the word."""
    async with SessionLocal() as db:
        holds = KbEntry.search.bool_op("@@")(func.phraseto_tsquery("simple", word))
        return await db.scalar(select(holds).where(KbEntry.id == entry_id))


async def age(server_id: UUID, by: timedelta) -> datetime:
    """Sets the last refresh of the server's facts that long ago, and returns it."""
    return await as_role(
        "UPDATE kb_facts SET refreshed_at = now() - CAST(:by AS interval) WHERE server_id = :id RETURNING refreshed_at",
        {"by": by, "id": server_id},
    )


def said(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == facts.__name__]


async def test_a_monitored_server_gets_a_profile_with_facts_and_empty_notes(world):
    await runs(world["web"].id, "shop-web-1")

    assert await facts.run_pass() == 1

    entry = await profile_of(world["web"].id)
    assert (entry.type, entry.title, entry.server_group_id) == ("server_profile", "web-01", world["group"])
    assert (entry.state, entry.current_version, entry.last_verified_at) == ("platform", 1, None)
    assert await entry_server_ids(entry.id) == {world["web"].id}
    [version] = await versions_of(entry.id)
    assert (version.body, version.author_type) == ("", "platform")

    stored = await facts_of(world["web"].id)
    assert stored.entry_id == entry.id
    assert stored.text.split("\n") == [
        "OS: Debian GNU/Linux 12 (bookworm)",
        "Kernel: 6.8.0-149-generic",
        "CPUs: 4",
        "Memory: 16.0 GiB",
        "Disks: / 100.0 GiB",
        "Listening TCP ports: 22, 443",
        "Containers: shop-web-1 (nginx:1.27)",
    ]
    assert stored.data["lines"][1] == ["Kernel", "6.8.0-149-generic"]
    assert stored.data_at == SEEN
    assert await finds(entry.id, "bookworm")

    [created] = await events(KB_ENTRY_CREATED)
    [changed] = await events(KB_ENTRY_FACTS_CHANGED)
    for event in (created, changed):
        assert (event.actor_type, event.actor_name, event.target_id) == ("system", "backend", str(entry.id))
        assert event.context["server_group_id"] == str(world["group"])
    assert changed.change == {"labels": [*SYSTEM_LABELS, "Containers"]}


async def test_an_unmonitored_and_a_windows_server_get_none(world):
    unmonitored = await monitored(world["group"], "web-02", state="not_monitored")
    windows = await monitored(world["group"], "win-01", os="windows")
    unread = await make_server(world["group"], "web-03")
    async with owner_session() as db:
        db.add(ServerStatus(server_id=unread.id, state="reachable"))
        db.add(ServerCheck(server_id=unread.id, kind="system", status="failed", checked_at=SEEN))
        await db.commit()

    assert await facts.run_pass() == 1

    for server in (unmonitored, windows, unread):
        assert await profile_of(server.id) is None


async def test_a_persons_profile_gets_facts_and_stays_verified(world):
    person = await person_author(world["ada"])
    written = draft(title="The shop", body="Restart nginx last.", server_ids=[world["web"].id])
    before = (await save_as(person, service.create, world["group"], "server_profile", written)).entry

    assert await facts.run_pass() == 1

    after = await profile_of(world["web"].id)
    assert after.id == before.id
    assert (after.state, after.current_version, after.updated_at) == ("verified", 1, before.updated_at)
    assert (after.title, after.last_verified_at) == ("The shop", before.last_verified_at)
    assert [version.body for version in await versions_of(after.id)] == ["Restart nginx last."]
    for word in ("shop", "nginx", "restart", "bookworm"):  # its title, tag, notes and facts
        assert await finds(after.id, word)
    assert len(await events(KB_ENTRY_CREATED)) == 1  # the person's
    assert len(await events(KB_ENTRY_FACTS_CHANGED)) == 1


async def test_facts_are_refreshed_after_six_hours(world):
    web = world["web"].id
    await facts.run_pass()
    await checked(web, SEEN + timedelta(hours=5), os="Debian GNU/Linux 13 (trixie)")

    await age(web, timedelta(hours=5, minutes=59))
    assert await facts.run_pass() == 0
    assert "bookworm" in (await facts_of(web)).text

    old = await age(web, timedelta(hours=6, minutes=1))
    assert await facts.run_pass() == 1

    stored = await facts_of(web)
    assert "trixie" in stored.text and stored.data_at == SEEN + timedelta(hours=5)
    assert stored.refreshed_at > old
    entry = await profile_of(web)
    assert await finds(entry.id, "trixie") and not await finds(entry.id, "bookworm")
    assert entry.current_version == 1
    assert await facts.run_pass() == 0


async def test_unchanged_facts_ask_no_vault_and_record_nothing(world):
    """Also when redaction changed the stored text."""
    web = world["web"].id
    await stored_secret("WEB_KEY", KEY.encode(), group_id=world["group"])
    await runs(web, f"job-{KEY}")
    await facts.run_pass()
    first = await facts_of(web)
    old = await age(web, timedelta(hours=7))
    await checked(web, SEEN + timedelta(hours=7))
    use_door(refusing_door())

    assert await facts.run_pass() == 1

    stored = await facts_of(web)
    assert (stored.text, stored.data) == (first.text, first.data)
    assert stored.data_at == SEEN + timedelta(hours=7) and stored.refreshed_at > old
    assert len(await events(KB_ENTRY_FACTS_CHANGED)) == 1


async def test_changed_facts_name_the_labels_alone(world):
    web = world["web"].id
    await runs(web, "shop-web-1")
    await facts.run_pass()
    await age(web, timedelta(hours=7))
    await checked(web, kernel="6.8.0-150-generic", ports=[])
    await as_role("DELETE FROM containers")

    await facts.run_pass()

    _, changed = await events(KB_ENTRY_FACTS_CHANGED)
    assert changed.change == {"labels": ["Kernel", "Listening TCP ports", "Containers"]}  # the last two have gone
    assert "6.8.0" not in str((changed.change, changed.context, changed.result_detail))


async def test_an_unreachable_servers_date_stays(world):
    web = world["web"].id
    await facts.run_pass()
    old = await age(web, timedelta(hours=7))
    await as_role("UPDATE server_status SET state = 'unreachable', reason = 'unreachable'")
    await as_role("UPDATE server_checks SET status = 'failed', checked_at = now()")

    assert await facts.run_pass() == 1

    stored = await facts_of(web)
    assert stored.data_at == SEEN and stored.refreshed_at > old


async def test_a_secret_in_a_container_name_is_redacted(world):
    web = world["web"].id
    await stored_secret("WEB_KEY", KEY.encode(), group_id=world["group"])
    await runs(web, f"job-{KEY}")
    await runs(web, "web", image=f"registry/{TOKEN}")

    await facts.run_pass()

    stored = await facts_of(web)
    assert "job-[REDACTED:WEB_KEY]" in stored.text and "[SECRET-LIKE]" in stored.text
    assert "\n".join(f"{label}: {value}" for label, value in stored.data["lines"]) == stored.text
    rows = "SELECT string_agg(f::text, '') || (SELECT string_agg(e::text, '') FROM kb_entries e) FROM kb_facts f"
    for secret in (KEY, TOKEN):
        assert secret not in stored.text and secret.lower() not in (await as_role(rows)).lower()


async def test_a_secret_like_line_leaves_the_next_lines_whole(world):
    """The scan takes a private key without an end for all the text after it."""
    web = world["web"].id
    await checked(web, os="-----BEGIN PRIVATE KEY-----")

    await facts.run_pass()

    assert (await facts_of(web)).data["lines"][:2] == [["OS", "[SECRET-LIKE]"], ["Kernel", "6.8.0-149-generic"]]


async def test_the_vault_down_stores_nothing(world, caplog):
    second = await monitored(world["group"], "web-02")
    door = facts.door()
    use_door(refusing_door())

    with caplog.at_level(logging.WARNING, logger=facts.__name__):
        assert await facts.run_pass() == 0

    assert [record.levelname for record in said(caplog)] == ["WARNING"]
    for server in (world["web"], second):
        assert (await profile_of(server.id), await facts_of(server.id)) == (None, None)
    use_door(door)
    assert await facts.run_pass() == 2


async def test_the_vault_lost_while_a_profile_is_made_leaves_no_profile(world, caplog):
    working = facts.door()

    class Lost(VaultDoor):
        """Redacts the facts, then answers no more."""

        async def redact_group(self, group_id, texts):
            use_door(refusing_door())
            return await working.redact_group(group_id, texts)

    use_door(Lost("http://vault-door", None))
    with caplog.at_level(logging.WARNING, logger=facts.__name__):
        assert await facts.run_pass() == 0

    assert [record.levelname for record in said(caplog)] == ["WARNING"]
    assert (await profile_of(world["web"].id), await facts_of(world["web"].id)) == (None, None)


async def test_one_groups_broken_secret_does_not_stop_the_others(world, caplog):
    await stored_secret("WEB_KEY", KEY.encode(), group_id=world["group"])
    await as_role("UPDATE secret_values SET ciphertext = decode('00', 'hex')")
    other = await monitored((await make_group("databases")).id, "db-01")

    with caplog.at_level(logging.WARNING, logger=facts.__name__):
        assert await facts.run_pass() == 1

    assert await facts_of(other.id) is not None
    [record] = said(caplog)
    assert record.levelname == "ERROR" and str(world["web"].id) in record.getMessage()


async def test_a_deleted_profile_comes_back_empty(world):
    person = await person_author(world["ada"])
    written = draft(body="Restart nginx last.", server_ids=[world["web"].id])
    old = (await save_as(person, service.create, world["group"], "server_profile", written)).entry
    await facts.run_pass()
    await save_as(person, service.delete, old.id)

    assert await facts.run_pass() == 1

    entry = await profile_of(world["web"].id)
    assert entry.id != old.id and entry.state == "platform"
    assert [version.body for version in await versions_of(entry.id)] == [""]
    assert (await facts_of(world["web"].id)).entry_id == entry.id


async def test_a_server_its_profile_let_go_takes_its_facts_to_a_new_one(world):
    """A person unlinked the server: the old profile keeps its notes, and is no longer found by the facts."""
    person = await person_author(world["ada"])
    written = draft(body="Restart nginx last.", server_ids=[world["web"].id])
    old = (await save_as(person, service.create, world["group"], "server_profile", written)).entry
    await facts.run_pass()
    await save_as(person, service.change, old.id, draft(body="Restart nginx last."), 1)
    assert await finds(old.id, "restart") and not await finds(old.id, "bookworm")

    assert await facts.run_pass() == 1

    entry = await profile_of(world["web"].id)
    assert entry.id != old.id
    assert (await facts_of(world["web"].id)).entry_id == entry.id


async def test_two_backends_make_one_profile(world):
    assert sorted(await asyncio.gather(facts.run_pass(), facts.run_pass())) == [0, 1]

    assert await profile_of(world["web"].id) is not None
    assert len(await events(KB_ENTRY_CREATED)) == 1


async def test_a_pass_does_nothing_while_another_backend_works(world):
    async with loops.one_at_a_time(SessionLocal, loops.FACTS) as taken:
        assert taken
        assert await facts.run_pass() == 0
    assert await facts.run_pass() == 1


async def test_a_race_with_a_person_who_writes_the_profile_is_no_error(world, caplog):
    """The person's profile is not committed yet when the pass makes its own: theirs stays, and the next pass gives it
    its facts."""
    person = await person_author(world["ada"])
    written = draft(body="Restart nginx last.", server_ids=[world["web"].id])
    waiting = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND query LIKE 'INSERT INTO kb_%'"
    with caplog.at_level(logging.WARNING, logger=facts.__name__):
        async with SessionLocal() as db:
            theirs = (await service.create(db, person, world["group"], "server_profile", written)).entry.id
            passing = asyncio.create_task(facts.run_pass())
            async with asyncio.timeout(10):
                while not await as_role(waiting):
                    assert not passing.done(), "the pass did not wait for the person"
                    await asyncio.sleep(0.02)
            await db.commit()
        assert await passing == 0

    assert said(caplog) == []
    assert (await profile_of(world["web"].id)).id == theirs
    assert await facts.run_pass() == 1
    assert (await facts_of(world["web"].id)).entry_id == theirs


async def test_a_pass_refreshes_the_oldest_first_and_so_many_at_most(world, monkeypatch):
    monkeypatch.setattr(facts, "BATCH", 1)
    second = await monitored(world["group"], "web-02")
    await facts.run_pass()
    await facts.run_pass()
    await age(world["web"].id, timedelta(hours=7))
    oldest = await age(second.id, timedelta(hours=9))
    new = await monitored(world["group"], "web-03")

    assert await facts.run_pass() == 1  # one without facts goes before every other
    assert await facts_of(new.id) is not None
    assert (await facts_of(second.id)).refreshed_at == oldest

    assert await facts.run_pass() == 1
    assert (await facts_of(second.id)).refreshed_at > oldest


async def test_one_bad_server_does_not_stop_the_others(world, monkeypatch, caplog):
    """Nor when there are as many bad ones as a pass refreshes. The log holds nothing of the error's text."""
    monkeypatch.setattr(facts, "BATCH", 1)
    await checked(world["web"].id, disks=[{"a private key": 1}])
    good = await monitored(world["group"], "web-02")

    with caplog.at_level(logging.WARNING, logger=facts.__name__):
        passes = [await facts.run_pass(), await facts.run_pass()]

    assert sorted(passes) == [0, 1]
    assert await facts_of(good.id) is not None
    assert {record.levelname for record in said(caplog)} == {"ERROR"}
    assert all("KeyError" in record.getMessage() for record in said(caplog))
    assert "a private key" not in caplog.text


async def test_the_loop_goes_on_after_a_failed_pass(monkeypatch):
    passes = []

    async def run_pass() -> int:
        passes.append(True)
        if len(passes) == 1:
            raise OSError("the database is away")
        raise asyncio.CancelledError

    monkeypatch.setattr(facts, "run_pass", run_pass)
    monkeypatch.setattr(facts, "EVERY", 0)
    with pytest.raises(asyncio.CancelledError):
        await facts.FactsLoop().run()
    assert len(passes) == 2
