"""kb_search and kb_read over MCP: an entry is found by an exact error code and by meaning, a model that is off, down
or slow never fails a search, and a session reaches only platform entries, those of the groups it works in and the
summaries its person may read. What is recorded of a search, and what of it goes to the embedding model, holds no
secret-like text."""

import asyncio
import json
import time
from uuid import UUID, uuid4

import pytest
from approvals_helpers import as_role
from auth_helpers import audit_rows, events
from conftest import owner_session
from gateway_helpers import TEST_KEY, make_agent_session, make_person
from kb_helpers import SEEN, checked
from kb_tools_helpers import (  # noqa: F401  (kb_world is a fixture)
    EMBEDDING_KEY,
    KbWorld,
    close_staging,
    kb_world,
    model_on,
)
from sqlalchemy import select
from vault_door_helpers import refusing_door

from app.agents.models import ToolCall
from app.core.db_roles import GATEWAY_ROLE
from app.gateway import tokens
from app.kb import facts
from app.kb.models import KbEntry
from app.metrics.overview import iso
from app.vault.door import use_door

VIEW = {
    "id", "title", "type", "group", "servers", "tags", "author_type", "state", "stale", "last_verified_at",
    "updated_at", "facts_as_of",
}  # fmt: skip
TOKEN = "ghp_" + "aB3dE6gH9jK2" * 3  # a token's shape, and nobody's
MASKED = "[SECRET-LIKE]"


async def search(world: KbWorld, query: str, *, token: str | None = None, **arguments) -> dict:
    """The answer of a kb_search that must run, as the Owner's agent unless told."""
    arguments = {"query": query, **arguments}
    is_error, answer = await world.call(token or world.inventory.owner_token, "kb_search", arguments)
    assert not is_error, answer
    return answer


def titles(answer: dict) -> list[str]:
    return [result["title"] for result in answer["results"]]


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list(await session.scalars(select(ToolCall).order_by(ToolCall.created_at)))


async def test_an_error_code_finds_its_entry_with_the_model_off(kb_world):
    group = kb_world.inventory.production.server_group_id
    await kb_world.write_entry(group, title="Oracle listener", body="Restart the database listener.")
    entry = await kb_world.write_entry(group, title="Night job", body="It stopped with ORA-12541: no listener.")

    answer = await search(kb_world, "ORA-12541")

    [result] = answer["results"]
    assert result["id"] == str(entry.id)
    assert result["matched_by"] == ["words"]
    assert result["excerpt"] == "It stopped with ORA-12541: no listener."
    assert answer["meaning_search"] == "off"
    assert kb_world.stub.requests == []


async def test_meaning_finds_an_entry_that_shares_no_word_with_the_query(kb_world):
    group = kb_world.inventory.staging.server_group_id
    await kb_world.write_entry(group, title="Browser warning", body="Renew the certificate.")
    entry = await kb_world.write_entry(group, title="Backups stopped", body="No space left on the disk.")
    await model_on(kb_world.stub)
    assert await kb_world.fill() == 2

    answer = await search(kb_world, "storage is full")

    first = answer["results"][0]
    assert (first["id"], first["matched_by"]) == (str(entry.id), ["meaning"])
    assert first["excerpt"] == "No space left on the disk."
    assert answer["meaning_search"] == "on"
    assert {request["authorization"] for request in kb_world.stub.requests} == {f"Bearer {EMBEDDING_KEY.decode()}"}


async def test_an_entry_found_both_ways_says_so(kb_world):
    await kb_world.write_entry(None, title="Backups stopped", body="ENOSPC: the disk is full.")
    await model_on(kb_world.stub)
    await kb_world.fill()

    [result] = (await search(kb_world, "ENOSPC"))["results"]

    assert result["matched_by"] == ["words", "meaning"]


@pytest.mark.parametrize("trouble", ["down", "slow", "vault_silent"])
async def test_a_model_in_trouble_leaves_the_search_by_words(kb_world, monkeypatch, trouble):
    await kb_world.write_entry(None, title="Backups stopped", body="ENOSPC on the backup server.")
    await model_on(kb_world.stub)
    if trouble == "down":
        kb_world.stub.status = 500
    elif trouble == "slow":
        # Long enough to open the key and send the request, which takes 0.3 s in a new process.
        monkeypatch.setattr("app.gateway.tools.kb.QUERY_SECONDS", 1)
        kb_world.stub.delay = 3
    else:
        use_door(refusing_door())

    started = time.monotonic()
    answer = await search(kb_world, "ENOSPC")

    assert time.monotonic() - started < 3
    assert len(kb_world.stub.requests) == (0 if trouble == "vault_silent" else 1)
    assert titles(answer) == ["Backups stopped"]
    assert answer["results"][0]["matched_by"] == ["words"]
    assert answer["meaning_search"] == "unavailable"


async def test_a_result_has_exactly_these_fields(kb_world):
    staging = kb_world.inventory.staging
    entry = await kb_world.write_entry(
        staging.server_group_id, title="Nginx down", body="Free port 80.", tags=["nginx"], server_ids=[staging.id]
    )
    await kb_world.write_entry(None, title="Nginx rules", body="House rules.", tags=[], by_agent=True)
    await as_role(
        "UPDATE kb_entries SET last_verified_at = '2025-01-02T03:04:05Z' WHERE id = :id", {"id": entry.id}
    )

    results = {result["title"]: result for result in (await search(kb_world, "nginx"))["results"]}

    assert set(results) == {"Nginx down", "Nginx rules"}
    ours, platform = results["Nginx down"], results["Nginx rules"]
    assert set(ours) == set(platform) == VIEW | {"excerpt", "matched_by"}
    assert {name: ours[name] for name in VIEW - {"last_verified_at", "updated_at"}} == {
        "id": str(entry.id),
        "title": "Nginx down",
        "type": "runbook",
        "group": "staging",
        "servers": ["web-1"],
        "tags": ["nginx"],
        "author_type": "human",
        "state": "verified",
        "stale": True,
        "facts_as_of": None,
    }
    assert ours["last_verified_at"].startswith("2025-01-02T03:04:05")
    assert ours["updated_at"] is not None
    assert (platform["group"], platform["servers"], platform["author_type"]) == (None, [], "agent")
    assert (platform["state"], platform["stale"], platform["last_verified_at"]) == ("unreviewed", False, None)


async def test_the_limit_cuts_the_results_and_the_event_says_so(kb_world):
    for n in range(7):
        await kb_world.write_entry(None, title=f"Nginx {n}", body="Restart it.")

    assert len((await search(kb_world, "nginx"))["results"]) == 5
    assert len((await search(kb_world, "nginx", limit=1))["results"]) == 1
    assert len((await search(kb_world, "nginx", limit=20))["results"]) == 7

    details = [event.result_detail for event in await events("tool_call.run")]
    assert [(d["results"], d["truncated"]) for d in details] == [(5, True), (1, True), (7, False)]
    assert details[1] == {
        "tool": "kb_search",
        "arguments": {"query": "nginx", "limit": 1},
        "results": 1,
        "meaning_search": "off",
        "truncated": True,
    }


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"query": ""},
        {"query": "x" * 501},
        {"query": "--"},
        {"query": "nginx", "limit": 0},
        {"query": "nginx", "limit": 21},
        {"query": "nginx", "type": "note"},
        {"query": "nginx", "tags": ["no spaces"]},
        {"query": "nginx", "group": "staging"},
    ],
)
async def test_arguments_that_do_not_fit_are_refused(kb_world, arguments):
    refused = await kb_world.call(kb_world.inventory.owner_token, "kb_search", arguments)

    assert refused == (True, {"error": "invalid_arguments"})
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", "invalid_arguments")


async def test_servers_type_and_tags_narrow_the_search(kb_world):
    staging, production = kb_world.inventory.staging, kb_world.inventory.production
    ours, theirs = staging.server_group_id, production.server_group_id
    await kb_world.write_entry(ours, title="Of web-1", server_ids=[staging.id], tags=["eu", "nginx"])
    await kb_world.write_entry(ours, title="Of staging", tags=["eu"], type="resolution")
    await kb_world.write_entry(theirs, title="Of db-1", server_ids=[production.id], tags=[])
    await kb_world.write_entry(None, title="Of the platform", tags=[])

    async def found(**arguments) -> set[str]:
        return set(titles(await search(kb_world, "port", **arguments)))

    assert await found() == {"Of web-1", "Of staging", "Of db-1", "Of the platform"}
    assert await found(servers=["WEB-1"]) == {"Of web-1", "Of staging", "Of the platform"}
    # db-1 runs Windows: nothing runs on it here, so it can be named, also with a server of another group.
    assert await found(servers=[str(production.id)]) == {"Of db-1", "Of the platform"}
    assert await found(servers=["db-1", "web-1", "db-1"]) == await found()
    assert await found(type="resolution") == {"Of staging"}
    assert await found(tags=["eu"]) == {"Of web-1", "Of staging"}
    assert await found(tags=["EU", "nginx"]) == {"Of web-1"}

    named = [(event.target_name, event.context.get("server_group_id")) for event in await events("tool_call.run")]
    assert named[:4] == [(None, None), ("web-1", str(ours)), ("db-1", str(theirs)), (None, None)]


async def test_a_hidden_server_is_refused_as_a_missing_one_and_recorded_blocked(kb_world):
    token = kb_world.inventory.operator_token

    hidden = await kb_world.call(token, "kb_search", {"query": "port", "servers": ["web-1", "db-1"]})
    missing = await kb_world.call(token, "kb_search", {"query": "port", "servers": ["nope"]})

    assert hidden == missing == (True, {"error": "server_not_found"})
    assert [(row.state, row.detail) for row in await tool_calls()] == [
        ("blocked", "not_visible"),
        ("failed", "server_not_found"),
    ]
    [event] = await events("tool_call.blocked")
    assert event.result_detail["server_id"] == str(kb_world.inventory.production.id)


@pytest.mark.parametrize("meaning", [False, True], ids=["words", "meaning"])
async def test_each_session_finds_only_its_groups_and_platform_entries(kb_world, meaning):
    inventory = kb_world.inventory
    await kb_world.write_entry(inventory.staging.server_group_id, title="Staging")
    await kb_world.write_entry(inventory.production.server_group_id, title="Production")
    await kb_world.write_entry(None, title="Platform")
    if meaning:
        await model_on(kb_world.stub)
        assert await kb_world.fill() == 3
    nobody = tokens.make(TEST_KEY, await make_agent_session(await make_person("nobody@example.com")))
    query = "proxy" if meaning else "port"  # near every entry, or in every one
    by = ["meaning"] if meaning else ["words"]

    async def found(token: str) -> set[str]:
        answer = await search(kb_world, query, token=token)
        assert all(result["matched_by"] == by for result in answer["results"])
        return set(titles(answer))

    assert await found(inventory.owner_token) == {"Staging", "Production", "Platform"}
    assert await found(inventory.admin_token) == {"Staging", "Platform"}
    assert await found(inventory.operator_token) == {"Staging", "Platform"}
    assert await found(nobody) == {"Platform"}

    await close_staging(kb_world)
    assert await found(inventory.owner_token) == {"Production", "Platform"}


async def test_a_token_in_a_query_is_neither_recorded_nor_sent_to_the_model(kb_world):
    await kb_world.write_entry(None, title="Nginx", body="Restart it.")
    await model_on(kb_world.stub)
    owner = kb_world.inventory.owner_token

    assert titles(await search(kb_world, f"nginx {TOKEN}")) == ["Nginx"]
    refusals = [
        await kb_world.call(owner, "kb_search", arguments)
        for arguments in (
            {"query": TOKEN},
            {"query": "nginx", "servers": [TOKEN]},
            {"query": "nginx", "tags": [TOKEN]},
            {"query": "nginx", TOKEN: TOKEN},
        )
    ]

    assert [answer["error"] for _, answer in refusals] == [
        "invalid_arguments", "server_not_found", "invalid_arguments", "invalid_arguments",
    ]  # fmt: skip
    rows = [row.arguments for row in await tool_calls()]
    assert rows == [
        {"query": f"nginx {MASKED}"},
        {"query": MASKED},
        {"query": "nginx", "servers": [MASKED]},
        {"query": "nginx", "tags": [MASKED]},
        {"query": "nginx"},
    ]
    [request] = kb_world.stub.requests
    [sent] = request["body"]["input"]
    assert sent.split() == ["nginx"]
    assert TOKEN.lower() not in json.dumps([rows, await audit_rows(), kb_world.stub.requests]).lower()


@pytest.mark.parametrize(
    ("tool", "arguments", "recorded"),
    [
        ("kb_search", {"query": "nginx\x00down"}, {"query": "nginxdown"}),
        ("kb_search", {"query": "nginx", "servers": ["web\x00-1"]}, {"query": "nginx", "servers": ["web-1"]}),
        ("kb_search", {"query": "nginx", "tags": ["e\x00u"]}, {"query": "nginx", "tags": ["eu"]}),
        ("kb_search", {"query": "nginx", "type": "run\x00book"}, {"query": "nginx", "type": "runbook"}),
        ("kb_search", {"query": TOKEN[:9] + "\x00" + TOKEN[9:]}, {"query": MASKED}),
        ("kb_read", {"entry_id": "ngi\x00nx"}, {"entry_id": "nginx"}),
    ],
)
async def test_a_nul_character_is_refused_and_recorded_without_it(kb_world, tool, arguments, recorded):
    await model_on(kb_world.stub)

    refused = await kb_world.call(kb_world.inventory.owner_token, tool, arguments)

    assert refused == (True, {"error": "invalid_arguments"})
    [row] = await tool_calls()
    assert (row.state, row.detail, row.arguments) == ("failed", "invalid_arguments", recorded)
    assert kb_world.stub.requests == []


async def test_kb_read_gives_the_whole_entry(kb_world):
    staging = kb_world.inventory.staging
    body = "# Fix\n\n" + "Free port 80. " * 100
    entry = await kb_world.write_entry(
        staging.server_group_id, title="Nginx down", body=body, server_ids=[staging.id], by_agent=True
    )
    [found] = (await search(kb_world, "nginx"))["results"]

    is_error, answer = await kb_world.call(
        kb_world.inventory.operator_token, "kb_read", {"entry_id": str(entry.id)}
    )

    assert not is_error
    assert set(answer) == VIEW | {"version", "body", "facts"}
    assert {name: answer[name] for name in VIEW} == {name: found[name] for name in VIEW}
    assert (answer["author_type"], answer["version"], answer["body"]) == ("agent", 1, body)
    assert (answer["facts_as_of"], answer["facts"]) == (None, None)
    row = (await tool_calls())[-1]
    assert (row.state, row.arguments, row.risk_class) == ("run", {"entry_id": str(entry.id)}, "platform_read")
    event = (await events("tool_call.run"))[-1]
    assert event.context["server_group_id"] == str(staging.server_group_id)
    assert event.result_detail == {
        "tool": "kb_read",
        "arguments": {"entry_id": str(entry.id)},
        "version": 1,
        "truncated": False,
    }


async def facts_read(world: KbWorld) -> None:
    """The collector read web-1, and the backend's pass stored its facts."""
    await checked(world.inventory.staging.id)
    use_door(world.backend_door)
    try:
        assert await facts.run_pass() == 1
    finally:
        use_door(world.gateway_door)


async def test_a_profile_is_found_and_read_by_its_facts(kb_world):
    await facts_read(kb_world)
    token = kb_world.inventory.operator_token

    [found] = (await search(kb_world, "6.8.0-149-generic", token=token))["results"]
    is_error, read = await kb_world.call(token, "kb_read", {"entry_id": found["id"]})

    assert (found["title"], found["state"], found["matched_by"]) == ("web-1", "platform", ["words"])
    assert "Kernel: 6.8.0-149-generic" in found["excerpt"]
    assert not is_error
    assert found["facts_as_of"] == read["facts_as_of"] == iso(SEEN)
    assert read["body"] == ""
    assert read["facts"][:2] == ["OS: Debian GNU/Linux 12 (bookworm)", "Kernel: 6.8.0-149-generic"]


async def test_an_excerpt_shows_the_notes_unless_only_the_facts_hold_the_words(kb_world):
    staging = kb_world.inventory.staging
    await kb_world.write_entry(
        staging.server_group_id,
        type="server_profile",
        title="The shop",
        body="No space left on the disk. Runs bookworm.",
        server_ids=[staging.id],
    )
    await facts_read(kb_world)
    await model_on(kb_world.stub)
    await kb_world.fill()

    async def shown(query: str) -> tuple[list[str], str]:
        [result] = (await search(kb_world, query))["results"]
        return result["matched_by"], result["excerpt"]

    notes = "No space left on the disk. Runs bookworm."
    assert (await shown("bookworm"))[1] == notes  # in both
    assert await shown("storage is full") == (["meaning"], notes)  # in neither
    assert "Kernel: 6.8.0-149-generic" in (await shown("6.8.0-149-generic"))[1]


async def test_everyone_reads_a_platform_entry(kb_world):
    entry = await kb_world.write_entry(None, title="House rules")
    nobody = tokens.make(TEST_KEY, await make_agent_session(await make_person("nobody@example.com")))

    is_error, answer = await kb_world.call(nobody, "kb_read", {"entry_id": str(entry.id)})

    assert (is_error, answer["title"], answer["group"]) == (False, "House rules", None)
    [event] = await events("tool_call.run")
    assert "server_group_id" not in event.context


async def test_missing_hidden_and_closed_entries_answer_alike(kb_world):
    inventory = kb_world.inventory
    hidden = await kb_world.write_entry(inventory.production.server_group_id)
    closed = await kb_world.write_entry(inventory.staging.server_group_id)
    await close_staging(kb_world)

    answers = [
        await kb_world.call(token, "kb_read", {"entry_id": str(entry_id)})
        for token, entry_id in (
            (inventory.operator_token, uuid4()),
            (inventory.operator_token, hidden.id),
            (inventory.owner_token, closed.id),
        )
    ]

    assert answers == [(True, {"error": "entry_not_found"})] * 3
    assert [(row.state, row.detail) for row in await tool_calls()] == [
        ("failed", "entry_not_found"),
        ("blocked", "not_visible"),
        ("blocked", "profile_not_allowed"),
    ]
    blocked = [(e.result_detail["entry_id"], e.context["server_group_id"]) for e in await events("tool_call.blocked")]
    assert blocked == [
        (str(hidden.id), str(hidden.server_group_id)),
        (str(closed.id), str(closed.server_group_id)),
    ]


async def assert_hidden(world: KbWorld, token: str, entry: KbEntry, detail: str, group_id: UUID | None) -> None:
    """The entry is neither found nor read with the token, and the read is recorded as blocked, with the group it was
    about if there is one."""
    assert str(entry.id) not in [result["id"] for result in (await search(world, "port", token=token))["results"]]

    assert await world.call(token, "kb_read", {"entry_id": str(entry.id)}) == (True, {"error": "entry_not_found"})

    row = (await tool_calls())[-1]
    assert (row.state, row.detail) == ("blocked", detail)
    event = (await events("tool_call.blocked"))[-1]
    assert event.result_detail == {"tool": "kb_read", "reason": detail, "entry_id": str(entry.id)}
    assert event.context.get("server_group_id") == (None if group_id is None else str(group_id))


async def test_a_session_finds_its_persons_own_summary(kb_world):
    inventory = kb_world.inventory
    staging = inventory.staging
    summary = await kb_world.write_summary(
        inventory.operator, [staging.server_group_id], title="Mine", server_ids=[staging.id]
    )

    [found] = (await search(kb_world, "port", token=inventory.operator_token))["results"]
    is_error, read = await kb_world.call(inventory.operator_token, "kb_read", {"entry_id": str(summary.id)})

    assert not is_error
    assert {name: found[name] for name in VIEW} == {name: read[name] for name in VIEW}
    assert (read["id"], read["type"], read["group"]) == (str(summary.id), "interaction_summary", None)
    assert (read["servers"], read["author_type"], read["state"]) == (["web-1"], "platform", "platform")
    assert read["body"] == "Port 80 was taken."


async def test_another_persons_summary_is_neither_found_nor_read(kb_world):
    inventory = kb_world.inventory
    # The Admin manages the group the Operator's session touched, and still does not read what was asked there.
    touched = await kb_world.write_summary(inventory.operator, [inventory.staging.server_group_id])
    untouched = await kb_world.write_summary(inventory.operator)

    for summary in (touched, untouched):
        await assert_hidden(kb_world, inventory.admin_token, summary, "not_visible", None)


async def test_an_owner_finds_every_summary(kb_world):
    inventory = kb_world.inventory
    auditor = await make_person("auditor@example.com", platform_role="auditor")
    auditor_token = tokens.make(TEST_KEY, await make_agent_session(auditor))
    summaries = [
        await kb_world.write_summary(inventory.owner, title="Owner's"),
        await kb_world.write_summary(inventory.admin, [inventory.staging.server_group_id], title="Admin's"),
        await kb_world.write_summary(inventory.operator, title="Operator's"),
    ]

    for token in (inventory.owner_token, auditor_token):
        assert set(titles(await search(kb_world, "port", token=token))) == {"Owner's", "Admin's", "Operator's"}
        for summary in summaries:
            is_error, read = await kb_world.call(token, "kb_read", {"entry_id": str(summary.id)})
            assert (is_error, read["title"]) == (False, summary.title)


async def test_a_summary_that_touched_a_closed_group_stays_hidden(kb_world):
    inventory = kb_world.inventory
    staging, production = inventory.staging.server_group_id, inventory.production.server_group_id
    owners = await kb_world.write_summary(inventory.owner, [production, staging], title="Both groups")
    open_one = await kb_world.write_summary(inventory.owner, [production], title="Production only")
    admins = await kb_world.write_summary(inventory.admin, [staging], title="Staging")
    await close_staging(kb_world)

    await assert_hidden(kb_world, inventory.owner_token, owners, "profile_not_allowed", staging)
    await assert_hidden(kb_world, inventory.owner_token, admins, "profile_not_allowed", staging)
    await assert_hidden(kb_world, inventory.admin_token, admins, "profile_not_allowed", staging)
    assert titles(await search(kb_world, "port")) == [open_one.title]


async def test_a_summary_that_touched_a_group_its_person_left_stays_hidden(kb_world):
    inventory = kb_world.inventory
    staging, production = inventory.staging.server_group_id, inventory.production.server_group_id
    summary = await kb_world.write_summary(inventory.operator, [staging, production])

    await assert_hidden(kb_world, inventory.operator_token, summary, "not_visible", production)


async def test_a_summary_that_touched_no_group_is_found(kb_world):
    inventory = kb_world.inventory
    nobody = await make_person("nobody@example.com")
    token = tokens.make(TEST_KEY, await make_agent_session(nobody))
    await kb_world.write_summary(nobody, title="A question")
    await kb_world.write_summary(inventory.operator, title="Another question")
    await close_staging(kb_world)

    assert titles(await search(kb_world, "port", token=token)) == ["A question"]
    assert titles(await search(kb_world, "port", token=inventory.operator_token)) == ["Another question"]


async def test_a_search_that_names_a_server_finds_its_summaries_only(kb_world):
    inventory = kb_world.inventory
    staging, production = inventory.staging, inventory.production
    groups = [staging.server_group_id, production.server_group_id]
    await kb_world.write_summary(inventory.owner, groups[:1], title="Of web-1", server_ids=[staging.id])
    await kb_world.write_summary(inventory.owner, groups[1:], title="Of db-1", server_ids=[production.id])
    await kb_world.write_summary(inventory.owner, groups, title="Of both", server_ids=[staging.id, production.id])
    await kb_world.write_summary(inventory.owner, title="Of no server")
    await kb_world.write_entry(None, title="Of the platform")

    async def found(**arguments) -> set[str]:
        return set(titles(await search(kb_world, "port", **arguments)))

    assert await found(servers=["web-1"]) == {"Of web-1", "Of both", "Of the platform"}
    assert await found(servers=["db-1"], type="interaction_summary") == {"Of db-1", "Of both"}
    assert await found() == {"Of web-1", "Of db-1", "Of both", "Of no server", "Of the platform"}


async def test_an_id_that_is_none_is_refused(kb_world):
    refused = await kb_world.call(kb_world.inventory.owner_token, "kb_read", {"entry_id": "nginx"})

    assert refused == (True, {"error": "invalid_arguments"})


async def test_no_transaction_is_open_while_the_model_works(kb_world):
    await kb_world.write_entry(None, title="Nginx")
    await model_on(kb_world.stub)
    kb_world.stub.delay = 1

    searching = asyncio.create_task(search(kb_world, "nginx", servers=["web-1"]))
    while not kb_world.stub.requests:
        assert not searching.done()
        await asyncio.sleep(0.01)
    open_ones = await as_role(
        "SELECT count(*) FROM pg_stat_activity WHERE usename = :role AND datname = current_database()"
        " AND state LIKE 'idle in transaction%'",
        {"role": GATEWAY_ROLE},
    )
    waiting = not searching.done()

    assert (await searching)["meaning_search"] == "on"
    assert waiting
    assert open_ones == 0
