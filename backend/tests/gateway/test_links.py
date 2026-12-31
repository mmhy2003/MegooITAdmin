"""A resolution is linked to the commands that ran in the session that writes it, from the platform's own records: the
finished ones on the servers of its group, whatever the agent says. In a write-up a session gets one new resolution per
group."""

from uuid import UUID

from agents_helpers import make_write_up
from approvals_helpers import as_role, insert_execution, make_allowlist_entry, make_tool_call
from auth_helpers import events
from conftest import owner_session
from gateway_helpers import TEST_KEY, make_agent_session
from kb_tools_helpers import KbWorld, kb_world  # noqa: F401  (kb_world is a fixture)
from sqlalchemy import func, select

from app.agents.models import ToolCall
from app.gateway import links, tokens
from app.kb.models import KbEntry, KbEntryCommand

NEW = {"type": "resolution", "title": "Nginx down", "body": "Free port 80."}


async def ran(
    world: KbWorld, session_id: UUID, server_id: UUID, command: str, *, exit_status: int = 0, finished: bool = True
) -> UUID:
    """The execution of a command that ran on the server in the agent session, or that still runs."""
    owner = world.inventory.owner
    execution_id = await insert_execution(
        server_id=server_id,
        command=command,
        allowlist_id=await make_allowlist_entry(server_id, command, owner),
        tool_call_id=await make_tool_call(owner, "server_read", session_id),
    )
    if finished:
        await as_role(
            "UPDATE executions SET finished_at = now(), exit_status = :status, timed_out = false WHERE id = :id",
            {"id": execution_id, "status": exit_status},
        )
    return execution_id


async def write(world: KbWorld, session_id: UUID, arguments: dict) -> dict:
    """The answer of a kb_write that must run, with an agent's token of the session."""
    is_error, answer = await world.call(tokens.make(TEST_KEY, session_id), "kb_write", arguments)
    assert not is_error, answer
    return answer


async def linked(entry_id: str) -> dict[UUID, int]:
    """The executions linked to the entry, each with the version it was linked at."""
    query = select(KbEntryCommand.execution_id, KbEntryCommand.linked_version)
    async with owner_session() as session:
        rows = await session.execute(query.where(KbEntryCommand.entry_id == UUID(entry_id)))
        return {execution_id: version for execution_id, version in rows}


async def count(model) -> int:
    async with owner_session() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def test_a_resolution_links_every_command_of_the_session_in_its_group(kb_world):
    staging = kb_world.inventory.staging
    session_id = await make_agent_session(kb_world.inventory.owner)
    worked = await ran(kb_world, session_id, staging.id, "systemctl stop apache2")
    failed = await ran(kb_world, session_id, staging.id, "systemctl start nginx", exit_status=1)
    await ran(kb_world, session_id, staging.id, "tail -f /var/log/syslog", finished=False)

    answer = await write(kb_world, session_id, {**NEW, "servers": ["web-1"]})

    assert answer["linked_commands"] == 2
    assert await linked(answer["id"]) == {worked: 1, failed: 1}
    [event] = await events("tool_call.run")
    assert (event.result_detail["linked_commands"], event.result_detail["arguments"]["version"]) == (2, 1)


async def test_commands_of_another_group_or_session_are_not_linked(kb_world):
    inventory = kb_world.inventory
    session_id, other_id = [await make_agent_session(inventory.owner) for _ in range(2)]
    await ran(kb_world, session_id, inventory.production.id, "uptime")
    await ran(kb_world, other_id, inventory.staging.id, "uptime")

    answer = await write(kb_world, session_id, {**NEW, "group": "staging"})

    assert answer["linked_commands"] == 0
    assert await count(KbEntryCommand) == 0


async def test_a_servers_group_is_the_one_it_is_in_now(kb_world):
    inventory = kb_world.inventory
    session_id = await make_agent_session(inventory.owner)
    execution_id = await ran(kb_world, session_id, inventory.production.id, "uptime")
    await as_role(
        "UPDATE servers SET server_group_id = :group WHERE id = :id",
        {"group": inventory.staging.server_group_id, "id": inventory.production.id},
    )

    before = await write(kb_world, session_id, {**NEW, "group": "production"})
    now = await write(kb_world, session_id, {**NEW, "group": "staging"})

    assert await linked(before["id"]) == {}
    assert await linked(now["id"]) == {execution_id: 1}


async def test_a_second_write_adds_only_the_new_commands(kb_world):
    staging = kb_world.inventory.staging
    session_id = await make_agent_session(kb_world.inventory.owner)
    first = await ran(kb_world, session_id, staging.id, "systemctl stop apache2")
    entry_id = (await write(kb_world, session_id, {**NEW, "servers": ["web-1"]}))["id"]
    second = await ran(kb_world, session_id, staging.id, "systemctl start nginx")

    answer = await write(kb_world, session_id, {"entry_id": entry_id, "base_version": 1, "body": "Stop apache."})

    assert (answer["version"], answer["linked_commands"]) == (2, 2)
    assert await linked(entry_id) == {first: 1, second: 2}


async def test_the_count_is_of_the_session_that_writes(kb_world):
    staging = kb_world.inventory.staging
    first_id, second_id = [await make_agent_session(kb_world.inventory.owner) for _ in range(2)]
    first = await ran(kb_world, first_id, staging.id, "systemctl stop apache2")
    entry_id = (await write(kb_world, first_id, {**NEW, "servers": ["web-1"]}))["id"]
    second = await ran(kb_world, second_id, staging.id, "systemctl start nginx")

    answer = await write(kb_world, second_id, {"entry_id": entry_id, "base_version": 1, "body": "Stop apache."})

    assert answer["linked_commands"] == 1
    assert await linked(entry_id) == {first: 1, second: 2}


async def test_two_groups_get_one_resolution_each_with_their_own_commands(kb_world):
    inventory = kb_world.inventory
    session_id = await make_agent_session(inventory.owner)
    on_staging = await ran(kb_world, session_id, inventory.staging.id, "systemctl start nginx")
    on_production = await ran(kb_world, session_id, inventory.production.id, "Restart-Service postgresql")
    await make_write_up(session_id)
    token = tokens.make(TEST_KEY, session_id, "write_up")

    answers = [await kb_world.call(token, "kb_write", {**NEW, "servers": [name]}) for name in ("web-1", "db-1")]

    assert [is_error for is_error, _ in answers] == [False, False], answers
    assert [await linked(answer["id"]) for _, answer in answers] == [{on_staging: 1}, {on_production: 1}]


async def test_what_the_agent_claims_is_never_linked(kb_world):
    staging = kb_world.inventory.staging
    session_id = await make_agent_session(kb_world.inventory.owner)
    other = await ran(kb_world, await make_agent_session(kb_world.inventory.owner), staging.id, "rm /tmp/fill")
    body = f"I ran `rm /tmp/fill` on web-1 (execution {other}) and `systemctl restart nginx`."

    answer = await write(kb_world, session_id, {**NEW, "body": body, "servers": ["web-1"]})

    assert answer["linked_commands"] == 0
    assert await count(KbEntryCommand) == 0


async def test_a_runbook_or_a_profile_links_nothing(kb_world):
    session_id = await make_agent_session(kb_world.inventory.owner)
    await ran(kb_world, session_id, kb_world.inventory.staging.id, "uptime")

    answers = [
        await write(kb_world, session_id, {**NEW, "type": type, "servers": ["web-1"]})
        for type in ("runbook", "server_profile")
    ]

    assert [answer["linked_commands"] for answer in answers] == [0, 0]
    assert await count(KbEntryCommand) == 0


async def test_an_entry_without_a_group_links_nothing(kb_world):
    session_id = await make_agent_session(kb_world.inventory.owner)
    await ran(kb_world, session_id, kb_world.inventory.staging.id, "uptime")
    entry = await kb_world.write_entry(None, type="resolution")

    async with kb_world.sessions() as db:
        assert await links.link(db, session_id, entry.id, None, 1) == 0
        await db.commit()

    assert await count(KbEntryCommand) == 0


async def test_a_second_new_resolution_in_a_write_up_is_refused_with_the_first_ones_id(kb_world):
    """The first one was written before the write-up. A second with an agent's token is stored, and the refusal still
    names the first. A runbook, and a new version of the first, are not second resolutions."""
    session_id = await make_agent_session(kb_world.inventory.owner)
    new = {**NEW, "servers": ["web-1"]}
    first = await write(kb_world, session_id, new)
    await write(kb_world, session_id, new)
    await make_write_up(session_id)
    token = tokens.make(TEST_KEY, session_id, "write_up")

    refused = await kb_world.call(token, "kb_write", new)

    assert refused == (True, {"error": "resolution_exists", "entry_id": first["id"]})
    assert await count(KbEntry) == 2
    async with owner_session() as session:
        [row] = await session.scalars(select(ToolCall).where(ToolCall.state == "failed"))
    assert row.detail == "resolution_exists"
    [event] = await events("tool_call.failed")
    assert event.result_detail == {"tool": "kb_write", "reason": "resolution_exists"}
    assert event.context["server_group_id"] == str(kb_world.inventory.staging.server_group_id)
    change = {"entry_id": first["id"], "base_version": 1, "body": "Stop apache."}
    for allowed in (change, {**new, "type": "runbook"}):
        is_error, answer = await kb_world.call(token, "kb_write", allowed)
        assert not is_error, answer


async def test_only_a_resolution_the_session_made_counts_as_its_first(kb_world):
    """Another session's resolution, also one this session changed, leaves room for a new one."""
    owner = kb_world.inventory.owner
    others = await write(kb_world, await make_agent_session(owner), {**NEW, "servers": ["web-1"]})
    session_id = await make_agent_session(owner)
    await write(kb_world, session_id, {"entry_id": others["id"], "base_version": 1, "body": "Stop apache."})
    await make_write_up(session_id)

    is_error, answer = await kb_world.call(
        tokens.make(TEST_KEY, session_id, "write_up"), "kb_write", {**NEW, "servers": ["web-1"]}
    )

    assert not is_error, answer


async def test_a_deleted_resolution_takes_its_links(kb_world):
    session_id = await make_agent_session(kb_world.inventory.owner)
    execution_id = await ran(kb_world, session_id, kb_world.inventory.staging.id, "uptime")
    answer = await write(kb_world, session_id, {**NEW, "servers": ["web-1"]})
    assert await linked(answer["id"]) == {execution_id: 1}

    await as_role("DELETE FROM kb_entries WHERE id = :id", {"id": answer["id"]}, "megooitadmin_api")

    assert await count(KbEntryCommand) == 0
    assert await as_role("SELECT count(*) FROM executions") == 1
