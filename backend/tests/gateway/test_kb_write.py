"""kb_write over MCP: an agent adds and changes entries in every group its session works in, each stored redacted and
waiting for review. A refusal has a name of its own and stores nothing, and no text of a title, tag or body reaches
the call's record."""

import json
from uuid import UUID, uuid4

import pytest
from agents_helpers import make_profile
from approvals_helpers import as_role
from auth_helpers import audit_rows, events
from conftest import owner_session
from executor_helpers import stored_secret
from kb_helpers import entry_server_ids
from kb_tools_helpers import KbWorld, kb_world  # noqa: F401  (kb_world is a fixture)
from sqlalchemy import func, select, text
from vault_door_helpers import refusing_door

from app.agents.models import ToolCall
from app.audit import AuditChainBusy
from app.gateway.tools import kb
from app.kb.models import KbEntry, KbVersion
from app.vault.door import use_door

GROUP_KEY = "group-wide-value"
TOKEN = "ghp_" + "aB3dE6gH9jK2" * 3  # a token's shape, and nobody's
NEW = {"type": "resolution", "title": "Nginx down", "body": "Free port 80.", "tags": ["nginx"]}


async def write(world: KbWorld, arguments: dict, token: str | None = None) -> dict:
    """The answer of a kb_write that must run, as the Operator's agent unless told."""
    is_error, answer = await world.call(token or world.inventory.operator_token, "kb_write", arguments)
    assert not is_error, answer
    return answer


async def refusal(world: KbWorld, arguments: dict, token: str | None = None) -> str:
    """The reason of a kb_write that must be refused, as the Owner's agent unless told. Nothing of it is stored."""
    before = await stored()
    is_error, answer = await world.call(token or world.inventory.owner_token, "kb_write", arguments)
    assert is_error, answer
    assert set(answer) == {"error"}
    assert await stored() == before
    return answer["error"]


async def stored() -> list[tuple]:
    """Every entry's current state and how many versions it has."""
    versions = select(func.count()).where(KbVersion.entry_id == KbEntry.id).scalar_subquery()
    query = select(KbEntry.id, KbEntry.title, KbEntry.tags, KbEntry.current_version, KbEntry.state, versions)
    async with owner_session() as session:
        return [tuple(row) for row in await session.execute(query.order_by(KbEntry.id))]


async def entry_of(entry_id: str) -> tuple[KbEntry, KbVersion]:
    """The entry and its current version."""
    async with owner_session() as session:
        entry = await session.get(KbEntry, UUID(entry_id))
        return entry, await session.get(KbVersion, (entry.id, entry.current_version))


async def tool_calls() -> list[ToolCall]:
    async with owner_session() as session:
        return list(await session.scalars(select(ToolCall).order_by(ToolCall.created_at)))


async def close_staging(world: KbWorld) -> None:
    """Staging lists no profile, so it is closed to the Owner's session."""
    profile = await make_profile("trusted")
    await as_role(
        "UPDATE agent_sessions SET agent_profile_id = :profile WHERE user_id = :user",
        {"profile": profile, "user": world.inventory.owner},
    )
    await as_role(
        "UPDATE server_groups SET agent_profile_rule = 'listed' WHERE id = :id",
        {"id": world.inventory.staging.server_group_id},
    )


async def test_a_new_entry_of_a_server_waits_for_review(kb_world):
    staging = kb_world.inventory.staging

    answer = await write(kb_world, {**NEW, "servers": ["WEB-1", str(staging.id)]})

    assert answer == {
        "id": answer["id"], "version": 1, "state": "unreviewed", "redacted": 0, "masked": 0, "markers": [],
    }  # fmt: skip
    entry, version = await entry_of(answer["id"])
    assert (entry.server_group_id, entry.type, entry.state) == (staging.server_group_id, "resolution", "unreviewed")
    assert (version.title, version.body, version.tags) == ("Nginx down", "Free port 80.", ["nginx"])
    assert (version.author_type, version.author_user_id) == ("agent", kb_world.inventory.operator)
    assert await entry_server_ids(entry.id) == {staging.id}


async def test_a_new_entry_of_a_group_links_no_server(kb_world):
    group_id = kb_world.inventory.staging.server_group_id

    by_name = await write(kb_world, {**NEW, "group": "Staging"})
    by_id = await write(kb_world, {**NEW, "group": str(group_id), "servers": []})

    for answer in (by_name, by_id):
        entry, _ = await entry_of(answer["id"])
        assert entry.server_group_id == group_id
        assert await entry_server_ids(entry.id) == set()


async def test_secrets_are_stored_as_markers_and_counted(kb_world):
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=kb_world.inventory.staging.server_group_id)

    answer = await write(kb_world, {**NEW, "body": f"Key {GROUP_KEY}, token {TOKEN}.", "servers": ["web-1"]})

    assert (answer["redacted"], answer["masked"], answer["markers"]) == (1, 1, ["GROUP_KEY"])
    _, version = await entry_of(answer["id"])
    assert version.body == "Key [REDACTED:GROUP_KEY], token [SECRET-LIKE]."
    [event] = await events("tool_call.run")
    assert {name: event.result_detail[name] for name in ("version", "redacted", "masked")} == {
        "version": 1, "redacted": 1, "masked": 1,
    }  # fmt: skip


async def test_a_change_keeps_what_is_left_out_and_waits_for_review(kb_world):
    staging = kb_world.inventory.staging
    entry = await kb_world.write_entry(
        staging.server_group_id, title="Nginx down", tags=["eu", "nginx"], server_ids=[staging.id]
    )
    assert entry.state == "verified"

    answer = await write(kb_world, {"entry_id": str(entry.id), "base_version": 1, "body": "Stop apache."})

    assert (answer["id"], answer["version"], answer["state"]) == (str(entry.id), 2, "unreviewed")
    changed, version = await entry_of(answer["id"])
    assert (changed.title, changed.tags, changed.state) == ("Nginx down", ["eu", "nginx"], "unreviewed")
    assert (version.body, version.author_type) == ("Stop apache.", "agent")
    assert await entry_server_ids(entry.id) == {staging.id}


async def test_a_change_replaces_what_it_names(kb_world):
    staging = kb_world.inventory.staging
    entry = await kb_world.write_entry(staging.server_group_id, tags=["nginx"], server_ids=[staging.id])

    await write(
        kb_world,
        {
            "entry_id": str(entry.id), "base_version": 1, "body": "Stop apache.",
            "title": "Port 80 taken", "tags": [], "servers": [],
        },
    )  # fmt: skip

    changed, _ = await entry_of(str(entry.id))
    assert (changed.title, changed.tags) == ("Port 80 taken", [])
    assert await entry_server_ids(entry.id) == set()


@pytest.mark.parametrize("closed", [False, True], ids=["hidden", "closed"])
async def test_what_the_session_may_not_work_in_answers_as_missing_and_is_recorded_blocked(kb_world, closed):
    inventory = kb_world.inventory
    if closed:
        server, group, token, why = inventory.staging, "staging", inventory.owner_token, "profile_not_allowed"
    else:
        server, group, token, why = inventory.production, "production", inventory.operator_token, "not_visible"
    entry = await kb_world.write_entry(server.server_group_id)
    if closed:
        await close_staging(kb_world)

    def three(server_ref: str, group_ref: str, entry_ref: str) -> list[dict]:
        return [
            {**NEW, "servers": [server_ref]},
            {**NEW, "group": group_ref},
            {"entry_id": entry_ref, "base_version": 1, "body": "Mine now."},
        ]

    unseen = [await refusal(kb_world, sent, token) for sent in three(server.name, group, str(entry.id))]
    missing = [await refusal(kb_world, sent, token) for sent in three("nope", "nope", str(uuid4()))]

    assert unseen == missing == ["server_not_found", "group_not_found", "entry_not_found"]
    assert [(row.state, row.detail) for row in await tool_calls()] == [("blocked", why)] * 3 + [
        ("failed", reason) for reason in missing
    ]
    blocked = await events("tool_call.blocked")
    assert [event.context["server_group_id"] for event in blocked] == [str(server.server_group_id)] * 3


async def test_an_operator_made_auditor_reads_and_no_longer_writes(kb_world):
    """An Auditor sees every group and writes in none. Their open session goes on, so each write asks again."""
    inventory = kb_world.inventory
    servers = (inventory.staging, inventory.production)
    entries = [await kb_world.write_entry(server.server_group_id) for server in servers]
    platform = await kb_world.write_entry(None)
    operator = {"id": inventory.operator}
    await as_role("DELETE FROM role_grants WHERE user_id = :id", operator)
    await as_role("UPDATE users SET platform_role = 'auditor' WHERE id = :id", operator)

    for server, group, entry in zip(servers, ("staging", "production"), entries, strict=True):
        for sent in (
            {**NEW, "servers": [server.name]},
            {**NEW, "group": group},
            {"entry_id": str(entry.id), "base_version": 1, "body": "Mine now."},
        ):
            assert await refusal(kb_world, sent, inventory.operator_token) == "not_allowed"
    change = {"entry_id": str(platform.id), "base_version": 1, "body": "Mine now."}
    assert await refusal(kb_world, change, inventory.operator_token) == "platform_entry_read_only"

    assert [(row.state, row.detail) for row in await tool_calls()] == [("blocked", "not_allowed")] * 6 + [
        ("failed", "platform_entry_read_only")
    ]
    blocked = await events("tool_call.blocked")
    assert [event.context["server_group_id"] for event in blocked] == [
        str(server.server_group_id) for server in servers for _ in range(3)
    ]
    assert [event.result_detail.get("entry_id") for event in blocked] == [
        None, None, str(entries[0].id), None, None, str(entries[1].id),
    ]  # fmt: skip
    is_error, answer = await kb_world.call(inventory.operator_token, "kb_read", {"entry_id": str(entries[1].id)})
    assert not is_error, answer


ENTRY = str(uuid4())
CHANGE = {"entry_id": ENTRY, "base_version": 1, "body": "Stop apache."}


@pytest.mark.parametrize(
    "arguments",
    [
        NEW,
        {**NEW, "servers": []},
        {"title": "Nginx down", "body": "Free port 80.", "group": "staging"},
        {"type": "resolution", "body": "Free port 80.", "group": "staging"},
        {**NEW, "title": "  ", "group": "staging"},
        {**NEW, "body": "", "group": "staging"},
        {**NEW, "body": "Free\x00port", "group": "staging"},
        {**NEW, "title": "Nginx\x00down", "group": "staging"},
        {**NEW, "group": "sta\x00ging"},
        {**NEW, "servers": ["web\x00-1"]},
        {**NEW, "tags": ["no spaces"], "group": "staging"},
        {**NEW, "type": "interaction_summary", "group": "staging"},
        {**NEW, "group": "staging", "base_version": 1},
        {"entry_id": ENTRY, "body": "Stop apache."},
        {"entry_id": ENTRY, "base_version": 1},
        {**CHANGE, "base_version": 0},
        {**CHANGE, "type": "runbook"},
        {**CHANGE, "group": "staging"},
    ],
)
async def test_arguments_that_do_not_fit_are_refused(kb_world, arguments):
    assert await refusal(kb_world, arguments) == "invalid_arguments"

    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", "invalid_arguments")


async def assert_refused(world: KbWorld, reason: str, arguments: dict) -> None:
    assert await refusal(world, arguments) == reason
    [row] = await tool_calls()
    assert (row.state, row.detail) == ("failed", reason)
    [event] = await events("tool_call.failed")
    assert event.result_detail == {"tool": "kb_write", "reason": reason}


async def test_a_platform_entry_is_read_only(kb_world):
    entry = await kb_world.write_entry(None)

    await assert_refused(kb_world, "platform_entry_read_only", {**CHANGE, "entry_id": str(entry.id)})


async def test_a_change_of_an_older_version_conflicts(kb_world):
    entry = await kb_world.write_entry(kb_world.inventory.staging.server_group_id)
    change = {**CHANGE, "entry_id": str(entry.id)}
    await write(kb_world, change)

    assert await refusal(kb_world, change) == "version_conflict"

    assert [(row.state, row.detail) for row in await tool_calls()] == [("run", None), ("failed", "version_conflict")]
    [event] = await events("tool_call.failed")
    assert event.context["server_group_id"] == str(entry.server_group_id)


async def test_a_server_has_one_profile(kb_world):
    staging = kb_world.inventory.staging
    await kb_world.write_entry(staging.server_group_id, type="server_profile", server_ids=[staging.id])

    await assert_refused(kb_world, "profile_exists", {**NEW, "type": "server_profile", "servers": ["web-1"]})


async def test_a_profile_needs_its_server(kb_world):
    await assert_refused(
        kb_world, "profile_needs_one_server", {**NEW, "type": "server_profile", "group": "staging"}
    )


async def test_a_server_of_another_group_is_unknown_to_the_group(kb_world):
    await assert_refused(kb_world, "unknown_server", {**NEW, "group": "staging", "servers": ["db-1"]})


async def test_servers_of_two_groups_have_no_common_entry(kb_world):
    await assert_refused(kb_world, "servers_in_several_groups", {**NEW, "servers": ["web-1", "db-1"]})


async def test_an_open_evidence_block_is_refused(kb_world):
    await assert_refused(
        kb_world, "evidence_unclosed", {**NEW, "body": "Seen:\n```evidence web-1\nport in use", "group": "staging"}
    )


async def test_a_secret_in_a_tag_is_refused(kb_world):
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=kb_world.inventory.staging.server_group_id)

    await assert_refused(kb_world, "secret_in_tags", {**NEW, "tags": [GROUP_KEY], "group": "staging"})

    [row] = await tool_calls()
    assert GROUP_KEY not in json.dumps([row.arguments, await audit_rows()])


async def test_an_interaction_summary_is_not_an_agents_to_change(kb_world):
    entry = await kb_world.write_entry(kb_world.inventory.staging.server_group_id)
    await as_role("UPDATE kb_entries SET type = 'interaction_summary' WHERE id = :id", {"id": entry.id})

    await assert_refused(kb_world, "type_not_writable", {**CHANGE, "entry_id": str(entry.id)})


async def test_nothing_is_stored_when_the_vault_door_is_down(kb_world):
    use_door(refusing_door())

    await assert_refused(kb_world, "redaction_unavailable", {**NEW, "group": "staging"})


async def test_the_record_holds_no_text_of_a_write(kb_world):
    staging = kb_world.inventory.staging
    title, tag, body, name = "canary-title", "canary-tag", "canary-body", "canary-name"
    new = {"type": "resolution", "title": title, "tags": [tag], "body": body, "servers": ["WEB-1"]}
    lengths = {"title_length": len(title), "tags_length": len(tag), "body_length": len(body)}

    answer = await write(kb_world, new)
    assert await refusal(kb_world, {**new, name: name}) == "invalid_arguments"
    change = {"entry_id": answer["id"], "base_version": 7, "title": title, "tags": [tag], "body": body}
    assert await refusal(kb_world, change) == "version_conflict"

    written = {"entry_id": answer["id"], "type": "resolution", "group": "staging", "servers": ["web-1"], **lengths}
    rows = await tool_calls()
    assert [row.arguments for row in rows] == [
        written,
        {"type": "resolution", "servers": ["WEB-1"], **lengths},
        {"entry_id": answer["id"], "base_version": 7, **lengths},
    ]
    [run] = await events("tool_call.run")
    assert run.context["server_group_id"] == str(staging.server_group_id)
    assert run.result_detail == {
        "tool": "kb_write", "arguments": written, "version": 1, "redacted": 0, "masked": 0, "truncated": False,
    }  # fmt: skip
    invalid, conflict = await events("tool_call.failed")
    assert invalid.result_detail["arguments"] == sorted(rows[1].arguments)
    kept = [run, invalid, conflict]
    assert "canary" not in json.dumps([[e.result_detail, e.context, e.change, e.target_name] for e in kept])
    # The entry's own event names its redacted title and tags, never its body.
    assert body not in json.dumps(await audit_rows())


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        ({}, {}),
        ({"entry_id": 7, "type": ["x"], "group": {}, "servers": "web-1", "base_version": True}, {}),
        ({"entry_id": "the text", "type": "the text", "title": 7, "body": None, "tags": "the text"}, {}),
        ({"base_version": 2**31}, {}),
        ({"base_version": 2**31 - 1}, {"base_version": 2**31 - 1}),
        ({"servers": ["web-1", 7, TOKEN]}, {"servers": ["web-1", "[SECRET-LIKE]"]}),
        ({"group": "sta\x00ging", "servers": ["web\x00-1"]}, {"group": "staging", "servers": ["web-1"]}),
        ({"group": TOKEN[:9] + "\x00" + TOKEN[9:]}, {"group": "[SECRET-LIKE]"}),
        ({"tags": ["ab", 7, "c"]}, {"tags_length": 3}),
        ({"group": "g" * 300, "servers": ["s"] * 60}, {"group": "g" * 255, "servers": ["s"] * 50}),
        ({"the text": "the text", "entry_id": ENTRY.upper()}, {"entry_id": ENTRY}),
    ],
)
def test_what_is_kept_of_any_arguments(sent, kept):
    assert kb.recorded_write(sent) == kept


async def test_the_entry_and_the_call_are_recorded_together(kb_world):
    answer = await write(kb_world, {**NEW, "servers": ["web-1"]})

    [created] = await events("kb_entry.created")
    [run] = await events("tool_call.run")
    assert (created.target_id, created.on_behalf_of_id) == (answer["id"], str(kb_world.inventory.operator))
    assert created.actor_id == run.actor_id
    async with owner_session() as session:
        entry_xmin = await session.scalar(text("SELECT xmin::text FROM kb_entries"))
        call_xmin = await session.scalar(text("SELECT xmin::text FROM tool_calls"))
    assert entry_xmin == call_xmin  # written by one transaction


async def test_nothing_is_stored_when_the_record_fails(kb_world, monkeypatch):
    written = []

    async def busy(session, event):
        written.append(await session.scalar(select(func.count()).select_from(KbEntry)))
        raise AuditChainBusy("the audit chain stayed locked")

    monkeypatch.setattr("app.gateway.dispatch.record", busy)

    assert await refusal(kb_world, {**NEW, "servers": ["web-1"]}) == "record_failed"

    assert written == [1]  # the entry was there, in the call's own transaction
    assert await stored() == []
    assert await events("kb_entry.created") == []
    assert await tool_calls() == []
