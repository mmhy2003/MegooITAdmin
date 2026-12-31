"""recall over MCP, with the worker's own token: before a task it gives the profiles of the servers a message is about
and the closest resolutions, from the groups the session works in and the platform's entries. A weak match is left out,
an entry given before comes again only with a new version, and the record names entries, never the message."""

import json
from datetime import UTC, datetime
from uuid import UUID

import pytest
from auth_helpers import audit_rows, events, make_server
from conftest import owner_session
from gateway_helpers import TEST_KEY
from kb_helpers import draft, save_as
from kb_tools_helpers import KbWorld, close_staging, kb_world, model_on  # noqa: F401  (kb_world is a fixture)
from sqlalchemy import select

from app.agents.models import ToolCall
from app.gateway import tokens
from app.inventory.models import Server
from app.kb import service
from app.kb.models import KbEntry, KbFacts
from app.vault.door import use_door

FACTS_AT = datetime(2026, 12, 29, 23, 30, tzinfo=UTC)
TOKEN = "ghp_" + "aB3dE6gH9jK2" * 3  # a token's shape, and nobody's
UNCHECKED = "No person has checked this entry."


def platform_token(agent_token: str) -> str:
    """The worker's own token for the session of an agent's token."""
    session_id, _ = tokens.read(TEST_KEY, agent_token)
    return tokens.make(TEST_KEY, session_id, "platform")


async def recall(world: KbWorld, message: str, *, token: str | None = None, **arguments) -> list[dict]:
    """The entries of a recall that must run, for the Owner's session unless told."""
    token = platform_token(token or world.inventory.owner_token)
    is_error, answer = await world.call(token, "recall", {"message": message, **arguments})
    assert not is_error, answer
    assert set(answer) == {"entries"}
    return answer["entries"]


def titles(entries: list[dict]) -> list[str]:
    return [entry["title"] for entry in entries]


async def staging_server(world: KbWorld, name: str) -> Server:
    return await make_server(world.inventory.staging.server_group_id, name)


async def write_fix(world: KbWorld, title: str, server: Server | None = None, **over) -> KbEntry:
    """A resolution of staging, or of the server's group with a link to it, that holds a code of its own."""
    group = world.inventory.staging.server_group_id if server is None else server.server_group_id
    values = {"body": "ENOSPC: remove the old logs.", "server_ids": [] if server is None else [server.id]} | over
    return await world.write_entry(group, type="resolution", title=title, **values)


async def write_profile(world: KbWorld, server: Server, body: str = "Runs the shop.") -> KbEntry:
    return await world.write_entry(
        server.server_group_id, type="server_profile", title=f"About {server.name}", body=body, server_ids=[server.id]
    )


async def write_empty_profile(world: KbWorld, server: Server) -> KbEntry:
    """A profile as the platform makes one: without notes."""
    values = draft(title=f"About {server.name}", body="", tags=[], server_ids=[server.id])
    use_door(world.backend_door)
    try:
        author = service.PlatformAuthor()
        return (await save_as(author, service.create, server.server_group_id, "server_profile", values)).entry
    finally:
        use_door(world.gateway_door)


async def write_facts(entry: KbEntry, server: Server, text: str) -> None:
    async with owner_session() as session:
        session.add(
            KbFacts(entry_id=entry.id, server_id=server.id, data={}, text=text, data_at=FACTS_AT, refreshed_at=FACTS_AT)
        )
        await session.commit()


async def tool_call() -> ToolCall:
    async with owner_session() as session:
        [row] = await session.scalars(select(ToolCall))
        return row


async def test_the_fix_of_web_01_is_given_for_web_02(kb_world):
    web_01 = await staging_server(kb_world, "web-01")
    await staging_server(kb_world, "web-02")
    fix = await write_fix(kb_world, "Backups stopped", web_01)

    entries = await recall(kb_world, "web-02 says ENOSPC")

    assert entries == [
        {
            "entry_id": str(fix.id),
            "version": 1,
            "type": "resolution",
            "title": "Backups stopped",
            "state": "verified",
            "group": "staging",
            "servers": ["web-01"],
            "text": "ENOSPC: remove the old logs.",
            "note": None,
        }
    ]


async def test_a_named_servers_profile_comes_first_with_facts_and_notes(kb_world):
    web = kb_world.inventory.staging
    fix = await write_fix(kb_world, "Backups stopped", web)
    profile = await write_profile(kb_world, web, "Runs the shop.")
    await write_facts(profile, web, "OS: Debian 13\nCPUs: 4")

    entries = await recall(kb_world, "ENOSPC on WEB-1")

    assert [(entry["entry_id"], entry["type"]) for entry in entries] == [
        (str(profile.id), "server_profile"),
        (str(fix.id), "resolution"),
    ]
    assert entries[0]["text"] == "Facts (as of 2026-12-29):\nOS: Debian 13\nCPUs: 4\n\nNotes:\nRuns the shop."
    assert entries[0]["servers"] == ["web-1"]


async def test_a_profile_gives_only_what_it_has(kb_world):
    only_notes, only_facts, nothing = [await staging_server(kb_world, f"app-{n}") for n in (1, 2, 3)]
    await write_profile(kb_world, only_notes, "Runs the shop.")
    await write_facts(await write_empty_profile(kb_world, only_facts), only_facts, "OS: Debian 13")
    await write_empty_profile(kb_world, nothing)

    entries = await recall(kb_world, "hello", servers=["app-1", "app-2", "app-3"])

    assert [(entry["title"], entry["state"], entry["text"], entry["note"]) for entry in entries] == [
        ("About app-1", "verified", "Notes:\nRuns the shop.", None),
        ("About app-2", "platform", "Facts (as of 2026-12-29):\nOS: Debian 13", None),
    ]


async def test_a_profile_never_gives_the_facts_of_a_server_it_let_go(kb_world):
    was, now = [await staging_server(kb_world, f"app-{n}") for n in (1, 2)]
    await write_facts(await write_profile(kb_world, now, "Runs the shop."), was, "OS: Debian 13")

    [entry] = await recall(kb_world, "hello", servers=["app-2"])

    assert entry["text"] == "Notes:\nRuns the shop."


async def test_hello_gives_nothing(kb_world):
    await write_fix(kb_world, "Hello", body="Hello, please check the server.")
    await model_on(kb_world.stub)
    await kb_world.fill()
    asked = len(kb_world.stub.requests)

    assert await recall(kb_world, "Hello, please check the server!") == []
    assert len(kb_world.stub.requests) == asked


async def test_a_weak_match_is_left_out_and_a_close_meaning_is_not(kb_world):
    await write_fix(kb_world, "Browser warning", body="Renew the certificate before the storage meeting.")
    await write_fix(kb_world, "Backups stopped", body="No space left on the disk.")

    assert await recall(kb_world, "storage is full") == []  # one shared word, and no model

    await model_on(kb_world.stub)
    assert await kb_world.fill() == 2
    assert titles(await recall(kb_world, "storage is full")) == ["Backups stopped"]


async def test_hidden_and_closed_groups_never_appear(kb_world):
    web, db = kb_world.inventory.staging, kb_world.inventory.production
    for server in (web, db):
        await write_profile(kb_world, server)
        await write_fix(kb_world, f"Fix of {server.name}", server)
    await kb_world.write_entry(None, type="resolution", title="Fix of the platform", body="ENOSPC: add a disk.")
    message = "ENOSPC on web-1 and db-1"
    operator = kb_world.inventory.operator_token

    async def found(token: str | None = None, **arguments) -> set[str]:
        return set(titles(await recall(kb_world, message, token=token, **arguments)))

    production = {"About db-1", "Fix of db-1"}
    staging = {"About web-1", "Fix of web-1"}
    assert await found() == staging | production | {"Fix of the platform"}
    assert await found(operator) == staging | {"Fix of the platform"}
    assert await found(operator, servers=["db-1", str(db.id), "nope"]) == staging | {"Fix of the platform"}

    await close_staging(kb_world)
    assert await found(servers=["web-1"]) == production | {"Fix of the platform"}


async def test_without_a_server_every_open_group_is_searched(kb_world):
    web, db = kb_world.inventory.staging, kb_world.inventory.production
    await write_fix(kb_world, "Fix of web-1", web)
    await write_fix(kb_world, "Fix of db-1", db)

    assert set(titles(await recall(kb_world, "ENOSPC"))) == {"Fix of web-1", "Fix of db-1"}
    assert titles(await recall(kb_world, "ENOSPC", token=kb_world.inventory.operator_token)) == ["Fix of web-1"]
    # With a server named, its group and the platform's entries are.
    assert titles(await recall(kb_world, "ENOSPC on db-1")) == ["Fix of db-1"]


async def test_an_unreviewed_entry_says_so(kb_world):
    await kb_world.write_entry(None, type="resolution", title="A guess", body="ENOSPC: add a disk.", by_agent=True)

    [entry] = await recall(kb_world, "ENOSPC")

    assert (entry["state"], entry["note"], entry["group"]) == ("unreviewed", UNCHECKED, None)


async def test_an_entry_given_before_comes_again_only_with_a_new_version(kb_world):
    web = kb_world.inventory.staging
    profile = await write_profile(kb_world, web)
    fix = await write_fix(kb_world, "Backups stopped", web)
    message = "ENOSPC on web-1"

    def given(profile_version: int, fix_version: int) -> list[dict]:
        return [
            {"entry_id": str(profile.id), "version": profile_version},
            {"entry_id": str(fix.id), "version": fix_version},
        ]

    assert len(await recall(kb_world, message)) == 2
    assert await recall(kb_world, message, given=given(1, 1)) == []

    async with owner_session() as session:
        person = await session.get(service.User, kb_world.inventory.owner)
    author = service.PersonAuthor(user=person, access=None, source=None)
    use_door(kb_world.backend_door)
    await save_as(author, service.change, fix.id, draft(body="ENOSPC: add a disk.", server_ids=[web.id]), 1)
    use_door(kb_world.gateway_door)

    [again] = await recall(kb_world, message, given=given(1, 1))
    assert (again["entry_id"], again["version"], again["text"]) == (str(fix.id), 2, "ENOSPC: add a disk.")
    assert await recall(kb_world, message, given=given(1, 2)) == []


async def test_at_most_three_resolutions_and_five_servers(kb_world):
    servers = [await staging_server(kb_world, f"app-{n}") for n in range(1, 8)]
    for server in servers:
        await write_profile(kb_world, server)
    fixes = [await write_fix(kb_world, f"Fix {n}") for n in range(4)]

    entries = await recall(
        kb_world, "ENOSPC on app-1, app-2, app-3, app-4, app-5 and app-7", servers=["app-6", "APP-6", "app-2"]
    )

    assert titles(entries[:5]) == ["About app-6", "About app-2", "About app-1", "About app-3", "About app-4"]
    assert [entry["type"] for entry in entries[5:]] == ["resolution"] * 3

    # The fourth comes when the first three were given.
    given = [{"entry_id": entry["entry_id"], "version": 1} for entry in entries]
    [last] = [entry for entry in await recall(kb_world, "ENOSPC", given=given) if entry["type"] == "resolution"]
    assert {UUID(entry["entry_id"]) for entry in [*entries[5:], last]} == {fix.id for fix in fixes}


async def test_a_linked_resolution_goes_above_a_near_equal(kb_world):
    await write_fix(kb_world, "Of web-1", kb_world.inventory.staging)
    await write_fix(kb_world, "ENOSPC")  # the code in its title puts it first

    assert titles(await recall(kb_world, "ENOSPC")) == ["ENOSPC", "Of web-1"]
    assert titles(await recall(kb_world, "ENOSPC on web-1")) == ["Of web-1", "ENOSPC"]


async def test_a_long_entry_is_cut(kb_world):
    web = kb_world.inventory.staging
    profile = await write_profile(kb_world, web, "The shop. " * 500)
    await write_facts(profile, web, "OS: Debian 13")
    fix = await write_fix(kb_world, "Backups stopped", web, body="ENOSPC again. " * 500)

    entries = await recall(kb_world, "ENOSPC on web-1")

    assert [entry["entry_id"] for entry in entries] == [str(profile.id), str(fix.id)]
    for entry in entries:
        assert 3900 < len(entry["text"]) <= 4000
        assert entry["text"].endswith(f"Read the rest with kb_read, entry_id {entry['entry_id']}.")
    assert entries[0]["text"].startswith("Facts (as of 2026-12-29):\nOS: Debian 13\n\nNotes:\nThe shop.")


async def test_the_record_keeps_ids_and_no_message(kb_world):
    inventory = kb_world.inventory
    fix = await write_fix(kb_world, "Backups stopped", inventory.staging)
    message = "The canary says ENOSPC on web-1"

    await recall(kb_world, message, token=inventory.admin_token, servers=["db-1", "WEB-1"])

    kept = {
        "message_length": len(message),
        "servers": ["web-1"],
        "given_entries": [{"entry_id": str(fix.id), "version": 1}],
    }
    row = await tool_call()
    assert (row.tool, row.state, row.risk_class, row.arguments) == ("recall", "run", "platform_read", kept)
    [event] = await events("tool_call.run")
    assert event.result_detail == {"tool": "recall", "arguments": kept, "entries": 1, "truncated": False}
    assert (event.actor_type, event.actor_name) == ("system", "gateway")
    assert event.on_behalf_of_id == str(inventory.admin)
    assert (event.target_name, event.context["server_group_id"]) == ("web-1", str(inventory.staging.server_group_id))
    assert "canary" not in json.dumps(await audit_rows())


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"message": ""},
        {"message": "canary " * 1200},
        {"message": "canary\x00"},
        {"message": "canary", "servers": ["web\x00-1"]},
        {"message": "canary", "servers": ["web-1"] * 51},
        {"message": "canary", "given": [{"entry_id": "nope", "version": 1}]},
        {"message": "canary", "given": [{"entry_id": str(UUID(int=1)), "version": 1}] * 201},
        {"message": "canary", "limit": "canary"},
        {"message": ["canary"], "servers": "canary"},
    ],
)
async def test_arguments_that_do_not_fit_are_refused_and_the_message_is_not_kept(kb_world, arguments):
    token = platform_token(kb_world.inventory.owner_token)

    assert await kb_world.call(token, "recall", arguments) == (True, {"error": "invalid_arguments"})

    row = await tool_call()
    assert (row.state, row.detail) == ("failed", "invalid_arguments")
    assert set(row.arguments) <= {"message_length", "servers"}
    assert "canary" not in json.dumps([row.arguments, await audit_rows()])


async def test_the_model_gets_the_start_of_the_message_without_its_secrets(kb_world):
    await model_on(kb_world.stub)

    await recall(kb_world, f"Password {TOKEN} for nginx. " + "The disk filled up. " * 300)

    [request] = kb_world.stub.requests
    [sent] = request["body"]["input"]
    assert sent.startswith("Password") and len(sent) <= 2000
    assert TOKEN not in json.dumps(kb_world.stub.requests)


async def test_an_agents_token_cannot_recall(kb_world):
    refused = await kb_world.call(kb_world.inventory.owner_token, "recall", {"message": "ENOSPC"})

    assert refused == (True, {"error": "unknown_tool"})


async def test_a_summary_is_never_given(kb_world):
    group = kb_world.inventory.staging.server_group_id
    await kb_world.write_summary(kb_world.inventory.owner, [group], title="ENOSPC on web-1", body="ENOSPC: fixed.")

    assert await recall(kb_world, "ENOSPC on web-1") == []
