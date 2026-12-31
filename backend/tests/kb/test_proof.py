"""The proof behind a resolution: the commands that ran for it, each with a link to the audit log for a reader who may
see that event, and the sessions in which it worked, which name no session, server or group the reader may not see. A
command's text is redacted and masked for everyone, and left out while the vault door does not answer."""

from datetime import UTC, datetime, timedelta

import pytest
from agents_helpers import make_session
from approvals_helpers import as_role
from audit_helpers import put_event
from auth_helpers import add_grant, make_group, make_server, make_user
from executor_helpers import stored_secret
from kb_helpers import agent_author, draft, link_commands, make_worked, person_author, ran, save_as
from vault_door_helpers import refusing_door

from app.audit import Actor
from app.core.db import SessionLocal
from app.executor import files
from app.kb import proof, service
from app.vault.door import use_door

READERS = ["person", "owner", "auditor", "admin", "operator"]
SECRET = "correct horse battery"
TOKEN = "ghp_" + "a1B2c3D4e5" * 3 + "f6G7h8"  # a token's shape, and nobody's


@pytest.fixture
async def world(vault_door):
    """A group and another one, with a server each, and their people: the group's Admin, an Operator, and the Operator
    whose agent session wrote a resolution of the group; the other group's Admin; an Owner and an Auditor."""
    group = await make_group("web")
    other = await make_group("databases")
    web = await make_server(group.id, "web-1")
    db1 = await make_server(other.id, "db-1")
    people = {}
    for key, platform_role, group_id, role in [
        ("owner", "owner", None, None),
        ("auditor", "auditor", None, None),
        ("admin", None, group.id, "admin"),
        ("operator", None, group.id, "operator"),
        ("person", None, group.id, "operator"),
        ("other_admin", None, other.id, "admin"),
    ]:
        user, _ = await make_user(email=f"{key}@example.com", name=key, platform_role=platform_role)
        if role is not None:
            await add_grant(user.id, group_id, role)
        people[key] = user
    access = {key: (await person_author(user)).access for key, user in people.items()}
    author = await agent_author(people["person"])
    entry = (await save_as(author, service.create, group.id, "resolution", draft(server_ids=[web.id]))).entry
    return {
        "group": group,
        "other": other,
        "web": web,
        "db": db1,
        "people": people,
        "access": access,
        "session": author.session.id,
        "entry": entry.id,
    }


async def commands(world, reader="owner", entry_id=None):
    async with SessionLocal() as db:
        return await proof.commands(db, world["access"][reader], entry_id or world["entry"])


async def worked(world, reader="owner", entry_id=None):
    async with SessionLocal() as db:
        return await proof.worked(db, world["access"][reader], entry_id or world["entry"])


async def platform_entry(world):
    author = await person_author(world["people"]["owner"])
    return (await save_as(author, service.create, None, "resolution", draft())).entry.id


async def test_the_commands_come_in_the_order_they_ran_with_their_results(world):
    person, session_id, web = world["people"]["person"], world["session"], world["web"]
    first, _ = await ran(person, session_id, web, "df -h")
    second, _ = await ran(person, session_id, web, "sleep 900", exit_status=None, timed_out=True)
    third, _ = await ran(person, session_id, web, "nginx -t", exit_status=1)
    fourth, _ = await ran(person, session_id, web, "uptime", exit_status=None, error="connection_lost")
    unlinked, _ = await ran(person, session_id, web, "whoami")
    await link_commands(world["entry"], fourth, third, version=2)
    await link_commands(world["entry"], second, first)

    found = await commands(world)

    assert unlinked not in {command.execution_id for command in found}
    assert [
        (c.execution_id, c.server, c.command, c.exit_status, c.timed_out, c.error, c.linked_version) for c in found
    ] == [
        (first, "web-1", "df -h", 0, False, None, 1),
        (second, "web-1", "sleep 900", None, True, None, 1),
        (third, "web-1", "nginx -t", 1, False, None, 2),
        (fourth, "web-1", "uptime", None, False, "connection_lost", 2),
    ]
    assert [c.finished_at for c in found] == sorted(c.finished_at for c in found)


async def test_a_command_links_its_event_for_those_who_may_read_it(world):
    person, session_id = world["people"]["person"], world["session"]
    first, one = await ran(person, session_id, world["web"], "df -h")
    second, two = await ran(person, session_id, world["web"], "nginx -t", exit_status=1)
    await link_commands(world["entry"], first, second)

    links = {reader: [c.audit_event for c in await commands(world, reader)] for reader in READERS}

    # The group's Admin reads the group's events, and the person those on their behalf. Another Operator reads neither.
    assert links == {reader: [one.seq, two.seq] for reader in READERS} | {"operator": [None, None]}


async def test_only_the_event_of_its_end_is_linked(world):
    execution_id, finished = await ran(world["people"]["person"], world["session"], world["web"])
    unrecorded, _ = await ran(world["people"]["person"], world["session"], world["web"], recorded=False)
    await link_commands(world["entry"], execution_id, unrecorded)
    await put_event(
        action="execution.started", actor=Actor.system("executor"), context={"execution_id": str(execution_id)}
    )

    found = await commands(world)

    assert [(c.execution_id, c.audit_event) for c in found] == [(execution_id, finished.seq), (unrecorded, None)]


async def test_of_a_file_write_only_its_path_is_shown(world):
    person, session_id, web = world["people"]["person"], world["session"], world["web"]
    created = files.canonical("/etc/app.conf", True, content="workers 4")
    edited = files.canonical("/etc/nginx.conf", True, edits=[("listen 80", "listen 8080")])
    first, _ = await ran(person, session_id, web, created, kind="file_write")
    second, _ = await ran(person, session_id, web, edited, kind="file_write")
    await link_commands(world["entry"], first, second)

    for reader in READERS:
        assert [c.command for c in await commands(world, reader)] == ["/etc/app.conf", "/etc/nginx.conf"]


async def test_a_commands_secrets_are_redacted_and_masked_for_every_reader(world):
    await stored_secret("DB_KEY", SECRET.encode(), group_id=world["group"].id)
    person, session_id, web = world["people"]["person"], world["session"], world["web"]
    typed, _ = await ran(person, session_id, web, f"mysql -p'{SECRET}'")
    like, _ = await ran(person, session_id, web, f"curl -u bot:{TOKEN} https://example.com")
    path, _ = await ran(
        person, session_id, web, files.canonical(f"/srv/{SECRET}/x", False, content="x"), kind="file_write"
    )
    await link_commands(world["entry"], typed, like, path)

    for reader in READERS:
        assert [c.command for c in await commands(world, reader)] == [
            "mysql -p'[REDACTED:DB_KEY]'",
            "curl -u bot:[SECRET-LIKE] https://example.com",
            "/srv/[REDACTED:DB_KEY]/x",
        ]


async def test_more_text_than_one_call_takes_is_redacted_in_several(world):
    """One text for the vault door holds 65,536 characters, and one call five texts: these need six."""
    await stored_secret("DB_KEY", SECRET.encode(), group_id=world["group"].id)
    person, session_id, web = world["people"]["person"], world["session"], world["web"]
    long = "echo " + "y" * 16_000
    ids = [(await ran(person, session_id, web, long))[0] for _ in range(21)]
    ids.append((await ran(person, session_id, web, f"login '{SECRET}'"))[0])
    await link_commands(world["entry"], *ids)

    found = await commands(world, "operator")

    assert [c.command for c in found] == [long] * 21 + ["login '[REDACTED:DB_KEY]'"]


async def test_the_vault_down_hides_the_text_of_the_commands_alone(world):
    execution_id, event = await ran(world["people"]["person"], world["session"], world["web"], f"login '{SECRET}'")
    await link_commands(world["entry"], execution_id)
    use_door(refusing_door())

    [found] = await commands(world, "owner")

    assert (found.command, found.server, found.exit_status, found.audit_event) == (None, "web-1", 0, event.seq)


async def test_a_command_keeps_the_name_of_a_server_deleted_since(world):
    execution_id, event = await ran(world["people"]["person"], world["session"], world["web"], "df -h")
    await link_commands(world["entry"], execution_id)
    await as_role("DELETE FROM servers WHERE id = :id", {"id": world["web"].id})

    [found] = await commands(world, "admin")

    assert (found.server, found.command, found.audit_event) == ("web-1", "df -h", event.seq)


async def test_the_sessions_come_newest_first_with_their_evidence(world):
    later = await make_session(world["people"]["admin"].id, None)
    at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await make_worked(world["entry"], world["session"], world["web"], worked_at=at)
    await make_worked(
        world["entry"], later, world["web"], worked_at=at + timedelta(days=1), version=2, evidence="df shows 40%."
    )

    found = await worked(world)

    assert [(w.at, w.version, w.evidence, w.server, w.group, w.profile_name, w.agent_session_id) for w in found] == [
        (at + timedelta(days=1), 2, "df shows 40%.", "web-1", "web", "probe", later),
        (at, 1, "The page answers 200 again.", "web-1", "web", "probe", world["session"]),
    ]


async def test_the_session_is_named_to_its_person_an_owner_and_an_auditor_only(world):
    await make_worked(world["entry"], world["session"], world["web"])

    named = {reader: (await worked(world, reader))[0].agent_session_id for reader in READERS}

    session_id = world["session"]
    assert named == {
        "person": session_id,
        "owner": session_id,
        "auditor": session_id,
        "admin": None,
        "operator": None,
    }


async def test_a_platform_entry_hides_the_server_of_a_group_the_reader_does_not_see(world):
    entry_id = await platform_entry(world)
    await make_worked(entry_id, world["session"], world["web"])

    seen = {}
    for reader in ("owner", "auditor", "operator", "other_admin"):
        [found] = await worked(world, reader, entry_id)
        assert found.evidence == "The page answers 200 again."
        seen[reader] = (found.server, found.group)

    assert seen == {
        "owner": ("web-1", "web"),
        "auditor": ("web-1", "web"),
        "operator": ("web-1", "web"),
        "other_admin": (None, None),
    }


async def test_a_server_deleted_since_is_named_to_a_platform_role_only(world):
    entry_id = await platform_entry(world)
    await make_worked(entry_id, world["session"], world["web"])
    await as_role("DELETE FROM servers WHERE id = :id", {"id": world["web"].id})

    seen = {}
    for reader in ("owner", "auditor", "operator"):
        [found] = await worked(world, reader, entry_id)
        seen[reader] = (found.server, found.group)

    assert seen == {"owner": ("web-1", "web"), "auditor": ("web-1", "web"), "operator": (None, None)}


async def test_a_moved_server_never_names_the_group_it_left(world):
    """The readers of its new group may not see the old one."""
    entry_id = await platform_entry(world)
    await make_worked(entry_id, world["session"], world["web"])
    await as_role(
        "UPDATE servers SET server_group_id = :group WHERE id = :id",
        {"group": world["other"].id, "id": world["web"].id},
    )

    [new] = await worked(world, "other_admin", entry_id)
    [old] = await worked(world, "operator", entry_id)

    assert (new.server, new.group) == ("web-1", "databases")
    assert (old.server, old.group) == (None, None)


async def test_an_entry_without_links_has_empty_lists(world):
    await make_worked(world["entry"], world["session"], world["web"])
    execution_id, _ = await ran(world["people"]["person"], world["session"], world["web"])
    await link_commands(world["entry"], execution_id)
    entry_id = await platform_entry(world)

    assert (await worked(world, "owner", entry_id), await commands(world, "owner", entry_id)) == ([], [])


async def test_the_sessions_are_counted_for_each_entry(world):
    twice, never = await platform_entry(world), await platform_entry(world)
    await make_worked(world["entry"], world["session"], world["web"])
    for _ in range(2):
        await make_worked(twice, await make_session(world["people"]["person"].id, None), world["db"])

    async with SessionLocal() as db:
        counts = await proof.counts(db, [world["entry"], twice, never])
        none = await proof.counts(db, [])

    assert (counts, none) == ({world["entry"]: 1, twice: 2}, {})
