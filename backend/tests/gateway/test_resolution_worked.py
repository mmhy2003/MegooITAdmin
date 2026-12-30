"""resolution_worked over MCP, with a write-up's token: the agent says that a resolution solved the problem, and the
platform checks the claim. The session must have written the resolution or received it, and a change must have
succeeded, after it was received when it was followed. A session counts once, and its evidence is kept redacted, in no
event."""

import json
from uuid import UUID, uuid4

import pytest
from agents_helpers import make_write_up
from approvals_helpers import as_role, end_tool_call, insert_execution, make_allowlist_entry, make_tool_call
from auth_helpers import audit_rows, events
from conftest import owner_session
from executor_helpers import stored_secret
from gateway_helpers import TEST_KEY, make_agent_session
from kb_tools_helpers import KbWorld, kb_world  # noqa: F401  (kb_world is a fixture)
from sqlalchemy import select
from vault_door_helpers import refusing_door

from app.agents.models import ToolCall
from app.gateway import tokens
from app.gateway.tools import kb
from app.inventory.models import Server
from app.kb.models import KbEntry, KbEntryCommand, KbWorked
from app.vault.door import use_door

GROUP_KEY = "group-wide-value"
TOKEN = "ghp_" + "aB3dE6gH9jK2" * 3  # a token's shape, and nobody's
EVIDENCE = "The page answers 200 again."
NEW = {"type": "resolution", "title": "Nginx down", "body": "ENOSPC: remove the old logs."}


async def writing_up(world: KbWorld, person: UUID | None = None) -> UUID:
    """A new agent session of the person, the Owner unless told, whose write-up runs."""
    session_id = await make_agent_session(person or world.inventory.owner)
    await make_write_up(session_id)
    return session_id


async def changed(
    world: KbWorld,
    session_id: UUID,
    server: Server | None = None,
    *,
    risk_class: str = "change",
    exit_status: int | None = 0,
    error: str | None = None,
    state: str = "run",
) -> UUID:
    """The execution of a command that ended now on the server, web-1 unless told, in the agent session."""
    server = server or world.inventory.staging
    owner, command = world.inventory.owner, f"systemctl restart {uuid4()}"
    tool_call_id = await make_tool_call(owner, risk_class, session_id)
    execution_id = await insert_execution(
        server_id=server.id,
        command=command,
        allowlist_id=await make_allowlist_entry(server.id, command, owner),
        tool_call_id=tool_call_id,
    )
    await as_role(
        "UPDATE executions SET finished_at = clock_timestamp(), exit_status = :status, error = :error WHERE id = :id",
        {"id": execution_id, "status": exit_status, "error": error},
    )
    await end_tool_call(tool_call_id, state, "completed")
    return execution_id


async def write(world: KbWorld, session_id: UUID, **over) -> str:
    """The ID of the resolution the session writes on web-1."""
    arguments = NEW | {"servers": ["web-1"]} | over
    is_error, answer = await world.call(tokens.make(TEST_KEY, session_id), "kb_write", arguments)
    assert not is_error, answer
    return answer["id"]


async def read(world: KbWorld, session_id: UUID, entry_id: str) -> None:
    is_error, answer = await world.call(tokens.make(TEST_KEY, session_id), "kb_read", {"entry_id": entry_id})
    assert not is_error, answer


async def recall(world: KbWorld, session_id: UUID, entry_id: str) -> None:
    """The platform gives the session the entry."""
    token = tokens.make(TEST_KEY, session_id, "platform")
    is_error, answer = await world.call(token, "recall", {"message": "web-1 says ENOSPC"})
    assert not is_error, answer
    assert [entry["entry_id"] for entry in answer["entries"]] == [entry_id]


async def report(world: KbWorld, session_id: UUID, entry_id: str, evidence: str = EVIDENCE) -> tuple[bool, dict]:
    token = tokens.make(TEST_KEY, session_id, "write_up")
    return await world.call(token, "resolution_worked", {"entry_id": entry_id, "evidence": evidence})


async def worked(world: KbWorld, session_id: UUID, entry_id: str, evidence: str = EVIDENCE) -> dict:
    """The answer of a report that must be taken."""
    is_error, answer = await report(world, session_id, entry_id, evidence)
    assert not is_error, answer
    return answer


async def records() -> list[KbWorked]:
    async with owner_session() as session:
        return list(await session.scalars(select(KbWorked).order_by(KbWorked.worked_at)))


async def reports() -> list[ToolCall]:
    query = select(ToolCall).where(ToolCall.tool == "resolution_worked").order_by(ToolCall.created_at)
    async with owner_session() as session:
        return list(await session.scalars(query))


async def assert_refused(world: KbWorld, session_id: UUID, entry_id: str, reason: str) -> None:
    """The report is refused with the reason alone, and only the refusal is recorded."""
    assert await report(world, session_id, entry_id) == (True, {"error": reason})
    assert await records() == []
    assert await events("kb_entry.worked") == []
    [row] = await reports()
    assert row.arguments == {"entry_id": entry_id, "evidence_length": len(EVIDENCE)}


async def test_the_writing_session_counts_as_the_first(kb_world):
    """Its change ran before it wrote the resolution."""
    staging = kb_world.inventory.staging
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)

    answer = await worked(kb_world, session_id, entry_id)

    assert answer == {"entry_id": entry_id, "version": 1, "worked": 1, "linked_commands": 1}
    [record] = await records()
    assert (str(record.entry_id), record.session_id, record.version) == (entry_id, session_id, 1)
    assert (record.evidence, record.server_id) == (EVIDENCE, staging.id)
    assert (record.server_name, record.group_name) == ("web-1", "staging")


@pytest.mark.parametrize("receive", [recall, read], ids=["recall", "kb_read"])
async def test_a_followed_resolution_counts_after_a_change(kb_world, receive):
    first = await writing_up(kb_world)
    await changed(kb_world, first)
    entry_id = await write(kb_world, first)
    await worked(kb_world, first, entry_id)
    second = await writing_up(kb_world)
    await receive(kb_world, second, entry_id)
    await changed(kb_world, second)

    answer = await worked(kb_world, second, entry_id)

    assert (answer["worked"], answer["linked_commands"]) == (2, 1)
    assert [record.session_id for record in await records()] == [first, second]


async def test_an_entry_read_by_another_form_of_its_id_was_received(kb_world):
    entry_id = await write(kb_world, await writing_up(kb_world))
    session_id = await writing_up(kb_world)
    await read(kb_world, session_id, entry_id.upper())
    await changed(kb_world, session_id)

    assert (await worked(kb_world, session_id, entry_id))["worked"] == 1


async def test_a_resolution_followed_and_then_changed_counts_with_its_new_version(kb_world):
    entry_id = await write(kb_world, await writing_up(kb_world))
    session_id = await writing_up(kb_world)
    await read(kb_world, session_id, entry_id)
    await changed(kb_world, session_id)
    change = {"entry_id": entry_id, "base_version": 1, "body": "Remove the old logs, then restart."}
    is_error, answer = await kb_world.call(tokens.make(TEST_KEY, session_id), "kb_write", change)
    assert not is_error, answer

    assert (await worked(kb_world, session_id, entry_id))["version"] == 2

    [record] = await records()
    assert record.version == 2


async def test_one_session_never_counts_twice(kb_world):
    """A second report changes nothing of the first, and links the commands that ran since."""
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)
    await worked(kb_world, session_id, entry_id)
    await changed(kb_world, session_id)

    answer = await worked(kb_world, session_id, entry_id, "It still answers.")

    assert (answer["worked"], answer["linked_commands"]) == (1, 2)
    [record] = await records()
    assert record.evidence == EVIDENCE
    assert len(await events("kb_entry.worked")) == 1


async def test_commands_link_when_a_followed_resolution_worked(kb_world):
    entry_id = await write(kb_world, await writing_up(kb_world))
    session_id = await writing_up(kb_world)
    await read(kb_world, session_id, entry_id)
    failed = await changed(kb_world, session_id, exit_status=1)
    fixed = await changed(kb_world, session_id)
    await changed(kb_world, session_id, kb_world.inventory.production)

    answer = await worked(kb_world, session_id, entry_id)

    assert answer["linked_commands"] == 2
    async with owner_session() as session:
        assert set(await session.scalars(select(KbEntryCommand.execution_id))) == {failed, fixed}


async def test_the_newest_changed_server_is_kept(kb_world):
    """A platform entry has no group: a change on any server counts, and no command is linked. Its evidence is redacted
    against the secrets of the changed server's group."""
    inventory = kb_world.inventory
    await stored_secret("PROD_KEY", GROUP_KEY.encode(), group_id=inventory.production.server_group_id)
    entry = await kb_world.write_entry(None, type="resolution")
    session_id = await writing_up(kb_world)
    await read(kb_world, session_id, str(entry.id))
    await changed(kb_world, session_id, inventory.staging)
    await changed(kb_world, session_id, inventory.production)

    answer = await worked(kb_world, session_id, str(entry.id), f"It answers with {GROUP_KEY}.")

    assert answer == {"entry_id": str(entry.id), "version": 1, "worked": 1, "linked_commands": 0}
    [record] = await records()
    assert (record.server_name, record.group_name) == ("db-1", "production")
    assert record.evidence == "It answers with [REDACTED:PROD_KEY]."


async def test_the_evidence_is_redacted_and_masked(kb_world):
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=kb_world.inventory.staging.server_group_id)
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)

    await worked(kb_world, session_id, entry_id, f"  Key {GROUP_KEY}, token {TOKEN}.  ")

    [record] = await records()
    assert record.evidence == "Key [REDACTED:GROUP_KEY], token [SECRET-LIKE]."


async def test_evidence_that_grows_with_its_markers_is_cut(kb_world):
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=kb_world.inventory.staging.server_group_id)
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)
    evidence = GROUP_KEY + "x" * (500 - len(GROUP_KEY))

    await worked(kb_world, session_id, entry_id, evidence)

    [record] = await records()
    assert record.evidence == ("[REDACTED:GROUP_KEY]" + "x" * 500)[:500]


async def test_no_event_holds_the_evidence(kb_world):
    staging = kb_world.inventory.staging
    session_id = await writing_up(kb_world, kb_world.inventory.operator)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)
    evidence = "canary-evidence"

    await worked(kb_world, session_id, entry_id, evidence)
    token = tokens.make(TEST_KEY, session_id, "write_up")
    sent = {"entry_id": entry_id, "evidence": evidence, "canary-name": "canary"}
    assert await kb_world.call(token, "resolution_worked", sent) == (True, {"error": "invalid_arguments"})

    [event] = await events("kb_entry.worked")
    assert (event.actor_type, event.actor_id) == ("agent", str(session_id))
    assert event.on_behalf_of_id == str(kb_world.inventory.operator)
    assert (event.target_type, event.target_id, event.target_name) == ("kb_entry", entry_id, "Nginx down")
    assert event.context == {
        "agent_session_id": str(session_id), "server_group_id": str(staging.server_group_id),
    }  # fmt: skip
    assert event.result_detail == {"version": 1, "worked": 1}
    kept = {"entry_id": entry_id, "evidence_length": len(evidence)}
    assert [row.arguments for row in await reports()] == [kept | {"version": 1}, kept]
    [run] = [event for event in await events("tool_call.run") if event.result_detail["tool"] == "resolution_worked"]
    assert run.result_detail == {
        "tool": "resolution_worked", "arguments": kept | {"version": 1}, "version": 1, "worked": 1,
        "linked_commands": 1, "truncated": False,
    }  # fmt: skip
    assert "canary" not in json.dumps(await audit_rows())


async def test_an_agents_token_cannot_report(kb_world):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)

    for token in (tokens.make(TEST_KEY, session_id), tokens.make(TEST_KEY, session_id, "platform")):
        sent = {"entry_id": entry_id, "evidence": EVIDENCE}
        assert await kb_world.call(token, "resolution_worked", sent) == (True, {"error": "unknown_tool"})

    assert await records() == []


async def test_only_a_resolution_can_have_worked(kb_world):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id, type="runbook")

    await assert_refused(kb_world, session_id, entry_id, "not_a_resolution")


async def test_a_resolution_neither_written_nor_received_is_refused(kb_world):
    """Another session's reading of it does not count, nor a search that found it, nor a reading that was refused."""
    owner = kb_world.inventory.owner
    entry_id = await write(kb_world, await writing_up(kb_world))
    await read(kb_world, await make_agent_session(owner), entry_id)
    session_id = await writing_up(kb_world)
    agents = tokens.make(TEST_KEY, session_id)
    is_error, found = await kb_world.call(agents, "kb_search", {"query": "ENOSPC"})
    assert [hit["id"] for hit in found["results"]] == [entry_id], is_error
    await as_role(
        "INSERT INTO tool_calls (id, session_id, tool, arguments, risk_class, state, finished_at) VALUES"
        " (gen_random_uuid(), :session, 'kb_read', jsonb_build_object('entry_id', CAST(:entry AS text)),"
        " 'platform_read', 'failed', now()) RETURNING id",
        {"session": session_id, "entry": entry_id},
    )
    await changed(kb_world, session_id)

    await assert_refused(kb_world, session_id, entry_id, "not_received")


async def test_a_change_before_the_resolution_was_received_does_not_count(kb_world):
    entry_id = await write(kb_world, await writing_up(kb_world))
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    await read(kb_world, session_id, entry_id)

    await assert_refused(kb_world, session_id, entry_id, "no_successful_change")


async def test_the_first_time_it_was_received_counts(kb_world):
    entry_id = await write(kb_world, await writing_up(kb_world))
    session_id = await writing_up(kb_world)
    await recall(kb_world, session_id, entry_id)
    await changed(kb_world, session_id)
    await read(kb_world, session_id, entry_id)

    assert (await worked(kb_world, session_id, entry_id))["worked"] == 1


@pytest.mark.parametrize(
    "ended",
    [
        {"exit_status": 1},
        {"exit_status": None, "error": "interrupted"},
        {"exit_status": 0, "error": "interrupted"},
        {"risk_class": "server_read"},
        {"state": "failed"},
    ],
    ids=["exit_status_1", "no_result", "error", "a_read", "a_failed_call"],
)
async def test_without_a_successful_change_it_is_refused(kb_world, ended):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id, **ended)
    entry_id = await write(kb_world, session_id)

    await assert_refused(kb_world, session_id, entry_id, "no_successful_change")


async def test_a_destructive_change_counts(kb_world):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id, risk_class="destructive")
    entry_id = await write(kb_world, session_id)

    assert (await worked(kb_world, session_id, entry_id))["worked"] == 1


async def test_a_change_in_another_group_or_session_does_not_count(kb_world):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id, kb_world.inventory.production)
    await changed(kb_world, await writing_up(kb_world))
    entry_id = await write(kb_world, session_id)

    await assert_refused(kb_world, session_id, entry_id, "no_successful_change")


async def test_a_person_who_no_longer_writes_in_the_group_is_refused(kb_world):
    inventory = kb_world.inventory
    session_id = await writing_up(kb_world, inventory.operator)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)
    await as_role("DELETE FROM role_grants WHERE user_id = :id", {"id": inventory.operator})
    await as_role("UPDATE users SET platform_role = 'auditor' WHERE id = :id", {"id": inventory.operator})

    await assert_refused(kb_world, session_id, entry_id, "not_allowed")

    [event] = await events("tool_call.blocked")
    assert event.result_detail == {"tool": "resolution_worked", "reason": "not_allowed", "entry_id": entry_id}
    assert event.context["server_group_id"] == str(inventory.staging.server_group_id)


async def test_a_hidden_resolution_answers_as_a_missing_one(kb_world):
    inventory = kb_world.inventory
    hidden = await kb_world.write_entry(inventory.production.server_group_id, type="resolution")
    session_id = await writing_up(kb_world, inventory.operator)

    answers = [await report(kb_world, session_id, entry_id) for entry_id in (str(hidden.id), str(uuid4()))]

    assert answers == [(True, {"error": "entry_not_found"})] * 2
    assert [(row.state, row.detail) for row in await reports()] == [
        ("blocked", "not_visible"),
        ("failed", "entry_not_found"),
    ]


async def test_nothing_is_stored_when_the_vault_door_is_down(kb_world):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)
    use_door(refusing_door())

    await assert_refused(kb_world, session_id, entry_id, "redaction_unavailable")


@pytest.mark.parametrize("evidence", ["", "   ", "x" * 501, "It\x00answers", 7])
async def test_evidence_that_does_not_fit_is_refused(kb_world, evidence):
    is_error, answer = await report(kb_world, await writing_up(kb_world), str(uuid4()), evidence)

    assert (is_error, answer) == (True, {"error": "invalid_arguments"})


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        ({}, {}),
        ({"entry_id": "the text", "evidence": 7, "the text": "the text"}, {}),
        ({"entry_id": "5B0F3C1E-7D2A-4C55-9A51-0D6F5A1C2B3D"}, {"entry_id": "5b0f3c1e-7d2a-4c55-9a51-0d6f5a1c2b3d"}),
        ({"evidence": "It\x00answers"}, {"evidence_length": 10}),
    ],
)
def test_what_is_kept_of_any_arguments(sent, kept):
    assert kb.recorded_worked(sent) == kept


async def test_a_deleted_resolution_takes_its_records(kb_world):
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    entry_id = await write(kb_world, session_id)
    await worked(kb_world, session_id, entry_id)

    await as_role("DELETE FROM kb_entries WHERE id = :id", {"id": entry_id}, "megooitadmin_api")

    async with owner_session() as session:
        assert await session.get(KbEntry, UUID(entry_id)) is None
    assert await records() == []
