"""The summaries' loop: every session that ended leaves one interaction summary, made from its records alone. It
waits for the session's write-up, is redacted against the whole vault, and one session's trouble never holds back
another's."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from agents_helpers import ASK, add_row, make_session, make_write_up
from approvals_helpers import (
    approve,
    as_role,
    decide,
    end_tool_call,
    insert_execution,
    make_allowlist_entry,
    make_approval,
    make_tool_call,
)
from auth_helpers import add_grant, events, make_group, make_server, make_user
from conftest import owner_session
from executor_helpers import stored_secret
from kb_helpers import draft, entry_server_ids, person_author, save_as
from sqlalchemy import select, text
from vault_door_helpers import refusing_door

from app.agents.models import AgentSession
from app.core.db import SessionLocal
from app.executor import files
from app.kb import loops, service, summaries
from app.kb.actions import KB_ENTRY_CREATED
from app.kb.models import SUMMARY, KbEntry, KbVersion
from app.kb.service import AgentAuthor
from app.vault.door import door, use_door

VAULT_KEY = "correct horse  battery"  # two spaces: a layout that folds them would hide it from the redactor
TOKEN = "ghp_" + "aB3dE6gH9jK2" * 3  # a token's shape, and nobody's


@pytest.fixture
async def world(vault_door):
    """Two groups with a server each, a secret of the second, and a person with a role in the first."""
    group = await make_group("web")
    web = await make_server(group.id, "web-01")
    elsewhere = await make_group("databases")
    db1 = await make_server(elsewhere.id, "db-01")
    await stored_secret("DB_KEY", VAULT_KEY.encode(), group_id=elsewhere.id)
    ada, _ = await make_user(email="ada@example.com", name="Ada Admin", platform_role=None)
    await add_grant(ada.id, group.id, "admin")
    return {"group": group.id, "web": web, "elsewhere": elsewhere.id, "db": db1, "ada": ada}


async def end(session_id: UUID, reason: str = "ended_by_person", ago: timedelta = timedelta(0)) -> None:
    """Ends the session `ago` with the platform's note, as its person or the worker does."""
    await add_row(session_id, "system", {"event": "session_ended", "reason": reason})
    await as_role(
        "UPDATE agent_sessions SET ended_at = now() - CAST(:ago AS interval) WHERE id = :id",
        {"id": session_id, "ago": ago},
    )


async def ended(world, *rows, reason: str = "ended_by_person", ago: timedelta = timedelta(0), **over) -> UUID:
    """A session of Ada with the transcript, a question unless told, that ended `ago`."""
    session_id = await make_session(world["ada"].id, None, *(rows or (ASK,)), **over)
    await end(session_id, reason, ago)
    return session_id


async def ran(
    world,
    session_id: UUID,
    command: str,
    *servers,
    exit_status: int | None = 0,
    risk_class: str = "change",
    unfinished: bool = False,
    **result,
) -> UUID:
    """A tool call of the session that ran the command on each server, web-01 unless told; `result` sets more columns
    of the executions. An unfinished one still runs."""
    tool_call_id = await make_tool_call(world["ada"].id, risk_class, session_id)
    sets = "".join(f", {column} = :{column}" for column in result)
    for server in servers or (world["web"],):
        execution_id = await insert_execution(
            server_id=server.id,
            command=command,
            allowlist_id=await make_allowlist_entry(server.id, command, world["ada"].id),
            tool_call_id=tool_call_id,
            server_name=server.name,
        )
        if unfinished:
            continue
        await as_role(
            f"UPDATE executions SET finished_at = clock_timestamp(), exit_status = :status{sets} WHERE id = :id",
            {"id": execution_id, "status": exit_status, **result},
        )
    if unfinished:
        return tool_call_id
    await end_tool_call(tool_call_id, "run", "completed")
    return tool_call_id


async def wrote(world, session_id: UUID, group: UUID | None = None, **over) -> KbEntry:
    """A resolution the session wrote, in Ada's group unless told."""
    async with SessionLocal() as db:
        author = AgentAuthor(session=await db.get(AgentSession, session_id), person_name="Ada Admin")
    return (await save_as(author, service.create, group or world["group"], "resolution", draft(**over))).entry


async def summary_of(session_id: UUID) -> KbEntry | None:
    async with owner_session() as db:
        return await db.scalar(select(KbEntry).where(KbEntry.agent_session_id == session_id))


async def body_of(session_id: UUID) -> str:
    entry = await summary_of(session_id)
    async with owner_session() as db:
        return (await db.get(KbVersion, (entry.id, 1))).body


def section(body: str, name: str) -> str:
    """The text under the heading."""
    return body.split(f"## {name}\n\n")[1].split("\n\n## ")[0]


async def state_of(session_id: UUID) -> str:
    return await as_role("SELECT summary_state FROM agent_sessions WHERE id = :id", {"id": session_id})


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        ("ended_by_person", "Ended by the person"),
        ("idle", "Ended after a day without a message"),
        ("token_budget", "Ended at the profile's token budget"),
        ("profile_deleted", "Ended because the agent profile was deleted"),
        ("person_disabled", "Ended because the person's account was disabled"),
    ],
)
async def test_each_way_a_session_ends_leaves_a_summary(world, reason, said):
    session_id = await ended(world, ASK, ("user", {"text": "And the disks?"}), reason=reason)

    assert await summaries.run_pass() == 1

    entry = await summary_of(session_id)
    assert (entry.type, entry.state, entry.title) == (SUMMARY, "platform", "How are the servers?")
    assert (entry.server_group_id, entry.reader_user_id, entry.tags) == (None, world["ada"].id, [])
    assert await state_of(session_id) == "written"
    body = await body_of(session_id)
    assert section(body, "Asked") == "- How are the servers?\n- And the disks?"
    assert section(body, "Done") == "Nothing was run on a server."
    assert section(body, "Ended").startswith(said + ", ")
    [event] = await events(KB_ENTRY_CREATED)
    assert (event.actor_type, event.actor_name) == ("system", "backend")
    assert event.context == {"agent_session_id": str(session_id)}


async def test_an_open_session_gets_none(world):
    session_id = await make_session(world["ada"].id, None, ASK)

    assert await summaries.run_pass() == 0
    assert await state_of(session_id) == "due"


async def test_a_session_without_a_title_gets_one(world):
    session_id = await ended(world, title=None)

    await summaries.run_pass()

    assert (await summary_of(session_id)).title == "Agent session"


async def test_the_summary_says_what_was_done(world):
    session_id = await make_session(world["ada"].id, None, ASK)
    web, db1, ada = world["web"], world["db"], world["ada"].id
    await ran(world, session_id, "df -h", risk_class="server_read")
    await ran(world, session_id, "uptime", web, db1, risk_class="server_read", exit_status=1)
    await ran(world, session_id, "sleep 900", exit_status=None, risk_class="server_read", timed_out=True)
    await ran(world, session_id, "true", exit_status=None, risk_class="server_read", error="connection_failed")
    rejected = await make_tool_call(ada, "change", session_id)
    await decide(await make_approval(rejected, web.id, "reboot", server_name="web-01"), "rejected", ada)
    await end_tool_call(rejected, "rejected", "rejected")
    blocked = await make_tool_call(ada, "change", session_id)
    await end_tool_call(blocked, "blocked", "forbidden")
    await as_role(
        "UPDATE tool_calls SET arguments = CAST(:sent AS jsonb) WHERE id = :id",
        {"id": blocked, "sent": json.dumps({"servers": ["web-09", 7], "command": "rm -rf /"})},
    )
    searched = await make_tool_call(ada, "platform_read", session_id)
    await as_role("UPDATE tool_calls SET tool = 'kb_search', state = 'run' WHERE id = :id", {"id": searched})
    await end(session_id)

    await summaries.run_pass()

    assert section(await body_of(session_id), "Done") == (
        "- run_command on web-01: ran\n"
        "  - `df -h`: exit 0\n"
        "- run_command on web-01, db-01: ran\n"
        "  - `uptime`: exit 1 on web-01\n"
        "  - `uptime`: exit 1 on db-01\n"
        "- run_command on web-01: ran\n"
        "  - `sleep 900`: timed out\n"
        "- run_command on web-01: ran\n"
        "  - `true`: failed: connection_failed\n"
        "- run_command on web-01: rejected\n"
        "- run_command on web-09: blocked"
    )


async def test_a_file_write_names_its_file_and_not_its_text(world):
    """The text may hold a secret that no vault knows, and the chat shows it."""
    session_id = await make_session(world["ada"].id, None, ASK)
    ada, web = world["ada"].id, world["web"]
    command = files.canonical("/etc/app.conf", True, edits=None, content="pin 4711")
    tool_call_id = await make_tool_call(ada, "change", session_id)
    approval_id = await make_approval(tool_call_id, web.id, command, kind="file_write", server_name="web-01")
    await approve(approval_id, ada)
    execution_id = await insert_execution(
        server_id=web.id,
        command=command,
        approval_id=approval_id,
        tool_call_id=tool_call_id,
        kind="file_write",
        server_name="web-01",
    )
    await as_role(
        "UPDATE executions SET finished_at = clock_timestamp(), exit_status = 0 WHERE id = :id", {"id": execution_id}
    )
    await as_role("UPDATE tool_calls SET tool = 'write_file' WHERE id = :id", {"id": tool_call_id})
    await end_tool_call(tool_call_id, "run", "completed")
    await make_write_up(session_id, "nothing_written")
    await end(session_id)

    await summaries.run_pass()

    body = await body_of(session_id)
    assert section(body, "Done") == "- write_file on web-01: ran\n  - `/etc/app.conf`: exit 0"
    assert "4711" not in body


async def test_the_summary_counts_the_tokens_of_the_write_ups_too(world):
    session_id = await make_session(world["ada"].id, None, ASK, ("assistant", {"text": "Fine."}))
    await as_role(
        "UPDATE agent_messages SET input_tokens = 1000, output_tokens = 20, cost_microusd = 12000"
        " WHERE session_id = :id AND role = 'assistant'",
        {"id": session_id},
    )
    await make_write_up(session_id, "nothing_written", input_tokens=500, output_tokens=3, cost_microusd=300)
    await end(session_id)
    await as_role(
        "UPDATE agent_sessions SET started_at = ended_at - interval '7 minutes' WHERE id = :id", {"id": session_id}
    )

    await summaries.run_pass()

    assert section(await body_of(session_id), "Used") == (
        "- Profile: probe\n- Model: openai/megoo-stub\n- Time: 7 minutes\n- Tokens: 1,500 in, 23 out\n"
        "- Cost: $0.0123\n"
    )


async def test_a_session_waits_for_its_write_up_for_thirty_minutes(world):
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "systemctl restart nginx")
    await end(session_id, ago=timedelta(minutes=29))

    assert await summaries.run_pass() == 0
    assert (await summary_of(session_id), await state_of(session_id)) == (None, "due")

    await end(session_id, ago=timedelta(minutes=31))
    assert await summaries.run_pass() == 1


async def test_a_running_write_up_is_waited_for_until_it_ends(world):
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "systemctl restart nginx")
    write_up = await make_write_up(session_id)
    await end(session_id, ago=timedelta(minutes=31))

    assert await summaries.run_pass() == 0

    await as_role(
        "UPDATE agent_write_ups SET state = 'nothing_written', finished_at = now() WHERE id = :id", {"id": write_up}
    )
    assert await summaries.run_pass() == 1


async def test_a_command_that_still_runs_is_waited_for(world):
    """Its person may stop the turn and end the session while an approved command goes on."""
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "make backup", unfinished=True)
    await end(session_id, ago=timedelta(minutes=29))

    assert await summaries.run_pass() == 0

    await end(session_id, ago=timedelta(minutes=31))
    assert await summaries.run_pass() == 1
    assert section(await body_of(session_id), "Done") == (
        "- run_command on web-01: not finished\n  - `make backup`: not finished"
    )


async def test_the_summary_links_the_resolution(world):
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "systemctl restart nginx")
    own = await wrote(world, session_id, title="Nginx down")
    person = await person_author(world["ada"])
    followed = (await save_as(person, service.create, world["group"], "resolution", draft(title="Disk full"))).entry
    unrelated = (await save_as(person, service.create, world["group"], "resolution", draft(title="Clock"))).entry
    await as_role(
        "INSERT INTO kb_worked (entry_id, session_id, version, evidence, server_name, group_name)"
        " VALUES (:entry, :session, 1, 'It answers.', 'web-01', 'web')",
        {"entry": followed.id, "session": session_id},
    )
    await make_write_up(session_id, "done", entry_id=own.id, entry_version=1)
    await end(session_id)

    assert await summaries.run_pass() == 1

    body = await body_of(session_id)
    assert section(body, "Resolution") == (
        f"- [Nginx down](/knowledge-base/{own.id})\n"
        f"- [Disk full](/knowledge-base/{followed.id}), reported as worked"
    )
    assert str(unrelated.id) not in body


async def test_a_skipped_write_up_does_not_hold_it_back(world):
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "systemctl restart nginx")
    await make_write_up(session_id, "skipped", reason="token_budget")
    await end(session_id, "token_budget")

    assert await summaries.run_pass() == 1
    assert section(await body_of(session_id), "Resolution") == "None written."


async def test_secrets_are_redacted_against_the_whole_vault_and_secret_like_text_is_masked(world):
    """The secret is of a group the session never touched."""
    session_id = await make_session(world["ada"].id, None, ("user", {"text": f"Try {VAULT_KEY} or {TOKEN}."}))
    await ran(world, session_id, f"login '{VAULT_KEY}'", risk_class="server_read")
    await end(session_id)

    await summaries.run_pass()

    body = await body_of(session_id)
    assert section(body, "Asked") == "- Try [REDACTED:DB_KEY] or [SECRET-LIKE]."
    assert "`login '[REDACTED:DB_KEY]'`" in body
    for row in [body, *[json.dumps(event.change) for event in await events(KB_ENTRY_CREATED)]]:
        assert "battery" not in row and TOKEN not in row


@pytest.mark.parametrize("secret", [VAULT_KEY, TOKEN])
async def test_a_secret_where_a_message_is_cut_leaves_no_half(world, secret):
    session_id = await ended(world, ("user", {"text": "x" * 484 + " " + secret}))

    await summaries.run_pass()

    assert secret[:8] not in await body_of(session_id)


async def test_many_long_texts_are_redacted_in_several_calls(world):
    """One text for the vault door holds 65,536 characters, and one call five texts: these need six."""
    long = ("user", {"text": "y" * 16_000})
    session_id = await ended(world, *[long] * 9, ("user", {"text": f"Try {VAULT_KEY}"}), *[long] * 13)

    assert await summaries.run_pass() == 1
    assert "\n- Try [REDACTED:DB_KEY]\n- and 13 more" in await body_of(session_id)


async def test_the_vault_down_leaves_it_due(world, caplog):
    first, second = await ended(world), await ended(world)
    answering = door()
    use_door(refusing_door())

    with caplog.at_level(logging.WARNING, logger=summaries.__name__):
        assert await summaries.run_pass() == 0

    assert [record.levelname for record in caplog.records if record.name == summaries.__name__] == ["WARNING"]
    for session_id in (first, second):
        assert (await summary_of(session_id), await state_of(session_id)) == (None, "due")
    use_door(answering)
    assert await summaries.run_pass() == 2


async def test_a_deleted_summary_is_not_made_again(world):
    session_id = await ended(world)
    await summaries.run_pass()
    owner, _ = await make_user()
    await save_as(await person_author(owner), service.delete, (await summary_of(session_id)).id)

    assert await summaries.run_pass() == 0
    assert await summary_of(session_id) is None


async def test_sessions_from_before_the_upgrade_get_none(world):
    session_id = await ended(world)
    await as_role("UPDATE agent_sessions SET summary_state = 'none' WHERE id = :id", {"id": session_id})

    assert await summaries.run_pass() == 0
    assert (await summary_of(session_id), await state_of(session_id)) == (None, "none")


async def test_two_backends_write_one_summary(world):
    session_id = await ended(world)

    assert sorted(await asyncio.gather(summaries.run_pass(), summaries.run_pass())) == [0, 1]

    assert await summary_of(session_id) is not None
    assert len(await events(KB_ENTRY_CREATED)) == 1


async def test_a_pass_does_nothing_while_another_backend_works(world):
    await ended(world)

    async with loops.one_at_a_time(SessionLocal, loops.SUMMARIES) as taken:
        assert taken
        assert await summaries.run_pass() == 0
        async with loops.one_at_a_time(SessionLocal, loops.FACTS) as other:
            assert other
    assert await summaries.run_pass() == 1


async def test_the_touched_groups_and_servers_are_kept(world):
    """A server that is gone is no link, and an entry written in a group touches it too."""
    third = await make_group("notes")
    gone = await make_server(world["group"], "old-01")
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "uptime", world["db"], gone, risk_class="server_read")
    await wrote(world, session_id, third.id)
    async with owner_session() as db:
        await db.execute(text("DELETE FROM servers WHERE id = :id"), {"id": gone.id})
        await db.commit()
    await end(session_id)

    await summaries.run_pass()

    entry = await summary_of(session_id)
    assert set(entry.touched_group_ids) == {world["elsewhere"], third.id}
    assert await entry_server_ids(entry.id) == {world["db"].id}
    assert "run_command on db-01, old-01: ran" in await body_of(session_id)


async def test_more_servers_than_an_entry_links_still_leave_a_summary(world, monkeypatch):
    monkeypatch.setattr(summaries, "MAX_SERVERS", 1)
    session_id = await make_session(world["ada"].id, None, ASK)
    await ran(world, session_id, "uptime", world["web"], world["db"], risk_class="server_read")
    await end(session_id)

    assert await summaries.run_pass() == 1

    entry = await summary_of(session_id)
    assert await entry_server_ids(entry.id) == {world["web"].id}
    assert set(entry.touched_group_ids) == {world["group"], world["elsewhere"]}


async def test_one_bad_session_does_not_stop_the_others(world, monkeypatch, caplog):
    """Nor when there are as many bad ones as a pass writes, all older than the good one."""
    monkeypatch.setattr(summaries, "BATCH", 1)
    monkeypatch.setattr(summaries, "TITLE_LENGTH", 201)  # one more than an entry's title may have
    bad = await ended(world, ("user", {"text": "x" * 201}), ago=timedelta(minutes=5))
    broken = await ended(world, ago=timedelta(minutes=4))
    good = await ended(world)
    record = summaries._record

    async def failing(db, session):
        if session.id == broken:
            raise KeyError("a private text")
        return await record(db, session)

    monkeypatch.setattr(summaries, "_record", failing)
    with caplog.at_level(logging.WARNING, logger=summaries.__name__):
        assert await summaries.run_pass() == 1

    assert await state_of(good) == "written"
    assert (await state_of(bad), await state_of(broken)) == ("due", "due")
    said = [record.getMessage() for record in caplog.records if record.name == summaries.__name__]
    assert len(said) == 2
    assert str(bad) in said[0] and "too_long" in said[0]
    assert str(broken) in said[1] and "KeyError" in said[1]
    assert "a private text" not in caplog.text


async def test_a_pass_writes_the_oldest_first_and_so_many_at_most(world, monkeypatch):
    monkeypatch.setattr(summaries, "BATCH", 2)
    newest = await ended(world)
    older = [await ended(world, ago=timedelta(minutes=minutes)) for minutes in (3, 9)]

    assert await summaries.run_pass() == 2

    assert await state_of(newest) == "due"
    assert {await state_of(session_id) for session_id in older} == {"written"}


async def test_the_loop_goes_on_after_a_failed_pass(monkeypatch):
    passes = []

    async def run_pass() -> int:
        passes.append(True)
        if len(passes) == 1:
            raise OSError("the database is away")
        raise asyncio.CancelledError

    monkeypatch.setattr(summaries, "run_pass", run_pass)
    monkeypatch.setattr(summaries, "EVERY", 0)
    with pytest.raises(asyncio.CancelledError):
        await summaries.SummaryLoop().run()
    assert len(passes) == 2
