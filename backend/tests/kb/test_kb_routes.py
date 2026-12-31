"""/api/kb: a group's Owner and Admins write its entries, Owners alone write platform entries, and everyone who sees
the group reads them. Each refusal answers its detail, and no 422 echoes what was sent."""

import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from approvals_helpers import as_role as as_owner
from auth_helpers import add_grant, events, make_group, make_server, make_user
from executor_helpers import stored_secret
from kb_helpers import (
    SEEN,
    agent_author,
    checked,
    draft,
    link_commands,
    make_summary,
    make_worked,
    monitored,
    person_author,
    ran,
    save_as,
)
from secrets_helpers import person
from vault_door_helpers import refusing_door

from app.access.actions import ACCESS_DENIED
from app.kb import facts, service
from app.kb.actions import KB_ENTRY_CHANGED, KB_ENTRY_CREATED, KB_ENTRY_DELETED, KB_ENTRY_RESTORED, KB_ENTRY_VERIFIED
from app.kb.schemas import EntryOut, SavedOut
from app.kb.terms import excerpt
from app.vault.door import use_door

GROUP_KEY = "group-wide-value"
ROLES = ["owner", "admin", "other_admin", "operator", "auditor"]
CANARY = "kb-canary-6f1d0c"


@pytest.fixture
async def world(api, clock):
    """A group with two servers and a secret, another group, and an entry of the group: version 1 by an Admin,
    version 2 by an agent session."""
    group = await make_group("kb routes")
    web = await make_server(group.id, "web-1")
    db1 = await make_server(group.id, "db-1")
    other = await make_group("kb other")
    far = await make_server(other.id, "far-1")
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=group.id)
    author, _ = await make_user(email="author@example.com", name="Author", platform_role=None)
    await add_grant(author.id, group.id, "admin")
    created = await save_as(
        await person_author(author), service.create, group.id, "resolution", draft(server_ids=[web.id])
    )
    await save_as(await agent_author(author), service.change, created.entry.id, draft(body="Port 80 was free."), 1)
    return {
        "group": group.id,
        "server": web,
        "web": web.id,
        "db": db1.id,
        "other": other.id,
        "far": far.id,
        "entry": created.entry.id,
    }


@asynccontextmanager
async def as_role(api, clock, world, role: str):
    """A signed-in browser of a new person who holds `role`."""
    platform_role = role if role in ("owner", "auditor") else None
    async with person(api, clock, f"{role.replace('_', '-')}@example.com", platform_role) as (user, client):
        if role in ("admin", "operator"):
            await add_grant(user.id, world["group"], role)
        elif role == "other_admin":
            await add_grant(user.id, world["other"], "admin")
        yield user, client


def new_entry(group_id, **fields) -> dict:
    return {
        "group_id": None if group_id is None else str(group_id),
        "type": "resolution",
        "title": "Nginx will not start",
        "body": "Port 80 was taken.",
        "tags": ["nginx"],
        "server_ids": [],
    } | fields


def changed(base_version: int, **fields) -> dict:
    return {"title": "Nginx will not start", "body": "Port 80 was taken again.", "base_version": base_version} | fields


@pytest.mark.parametrize("role", ROLES)
async def test_every_write_route_as_each_role(api, clock, world, role):
    entry = f"/api/kb/entries/{world['entry']}"
    async with as_role(api, clock, world, role) as (_, client):
        answers = [
            await client.post("/api/kb/entries", json=new_entry(world["group"], server_ids=[str(world["web"])])),
            await client.put(entry, json=changed(2)),
            await client.post(f"{entry}/restore", json={"version": 1, "base_version": 3}),
            await client.post(f"{entry}/verify", json={"version": 4}),
            await client.delete(entry),
        ]

    statuses = [answer.status_code for answer in answers]
    if role in ("owner", "admin"):
        assert statuses == [201, 200, 200, 200, 204], [answer.text for answer in answers]
        for action in (KB_ENTRY_CREATED, KB_ENTRY_CHANGED, KB_ENTRY_RESTORED, KB_ENTRY_VERIFIED, KB_ENTRY_DELETED):
            # The fixture created the entry and the agent changed it.
            assert len(await events(action)) == (2 if action in (KB_ENTRY_CREATED, KB_ENTRY_CHANGED) else 1), action
        assert await events(ACCESS_DENIED) == []
        return

    status, detail = (404, "not_found") if role == "other_admin" else (403, "forbidden")
    assert statuses == [status] * 5
    assert all(answer.json() == {"detail": detail} for answer in answers)
    denied = await events(ACCESS_DENIED)
    assert len(denied) == 5
    assert {event.result_detail["required"] for event in denied} == {"kb_manager"}
    assert [event.result_detail["route"] for event in denied] == [
        "POST /api/kb/entries",
        "PUT /api/kb/entries/{entry_id}",
        "POST /api/kb/entries/{entry_id}/restore",
        "POST /api/kb/entries/{entry_id}/verify",
        "DELETE /api/kb/entries/{entry_id}",
    ]
    # Only the fixture's writes.
    assert (len(await events(KB_ENTRY_CREATED)), len(await events(KB_ENTRY_CHANGED))) == (1, 1)


async def test_a_platform_entry_is_written_only_by_an_owner(api, clock, world):
    async with as_role(api, clock, world, "owner") as (_, owner):
        created = await owner.post("/api/kb/entries", json=new_entry(None, title="How we name servers"))
    assert created.status_code == 201, created.text
    entry = f"/api/kb/entries/{created.json()['id']}"

    async with as_role(api, clock, world, "admin") as (_, admin):
        refused = await admin.post("/api/kb/entries", json=new_entry(None))
        change = await admin.put(entry, json=changed(1))
        read = await admin.get(entry)

    assert (refused.status_code, refused.json()) == (403, {"detail": "forbidden"})
    assert (change.status_code, change.json()) == (404, {"detail": "not_found"})
    assert (read.status_code, read.json()["title"], read.json()["can_manage"]) == (200, "How we name servers", False)


@pytest.mark.parametrize("role", ROLES)
async def test_reads_as_each_role(api, clock, world, role):
    entry = f"/api/kb/entries/{world['entry']}"
    async with as_role(api, clock, world, role) as (_, client):
        answers = [
            await client.get(entry),
            await client.get(f"{entry}/versions"),
            await client.get(f"{entry}/versions/1"),
        ]

    if role == "other_admin":
        assert [(a.status_code, a.json()) for a in answers] == [(404, {"detail": "not_found"})] * 3
        assert len(await events(ACCESS_DENIED)) == 3
        return
    assert [answer.status_code for answer in answers] == [200, 200, 200]
    read, versions, first = (answer.json() for answer in answers)
    assert (read["body"], read["state"], read["current_version"]) == ("Port 80 was free.", "unreviewed", 2)
    assert read["can_manage"] is (role in ("owner", "admin"))
    assert [version["number"] for version in versions] == [2, 1]
    assert (first["number"], first["body"], first["author_type"]) == (1, "Port 80 was taken.", "human")


async def test_a_summary_answers_404_to_a_group_admin_and_only_an_owner_deletes_it(api, clock, world):
    async with as_role(api, clock, world, "operator") as (user, reader):
        summary = await make_summary(user, [world["group"]], server_ids=[world["web"]])
        entry = f"/api/kb/entries/{summary.id}"
        reads = [entry, f"{entry}/versions", f"{entry}/versions/1"]
        own = [await reader.get(path) for path in reads]
        own_delete = await reader.delete(entry)
    async with as_role(api, clock, world, "admin") as (_, admin):
        hidden = [await admin.get(path) for path in reads]
        hidden.append(await admin.delete(entry))
        listed = await admin.get("/api/kb/entries", params={"type": "interaction_summary"})
    async with as_role(api, clock, world, "auditor") as (_, auditor):
        audited = [await auditor.get(path) for path in reads]
        audited_delete = await auditor.delete(entry)

    assert [answer.status_code for answer in own + audited] == [200] * 6
    assert (own[0].json()["state"], own[0].json()["can_manage"]) == ("platform", False)
    for answer in (*hidden, own_delete, audited_delete):
        assert (answer.status_code, answer.json()) == (404, {"detail": "not_found"})
    assert listed.json() == {"items": [], "has_more": False}
    denied = [(event.result_detail["required"], event.actor_name) for event in await events(ACCESS_DENIED)]
    assert denied == [
        ("kb_manager", "operator"),
        *[("kb_reader", "admin")] * 3,
        ("kb_manager", "admin"),
        ("kb_manager", "auditor"),
    ]

    async with as_role(api, clock, world, "owner") as (_, owner):
        assert [(await owner.get(path)).status_code for path in reads] == [200] * 3
        change = await owner.put(entry, json=changed(1))
        deleted = await owner.delete(entry)
        gone = await owner.get(entry)
    assert (change.status_code, change.json()) == (422, {"detail": "type_not_writable"})
    assert (deleted.status_code, gone.status_code) == (204, 404)


async def test_a_missing_entry_or_version_answers_404(api, clock, world):
    async with as_role(api, clock, world, "owner") as (_, owner):
        missing = await owner.get(f"/api/kb/entries/{uuid4()}")
        version = await owner.get(f"/api/kb/entries/{world['entry']}/versions/9")
        change = await owner.put(f"/api/kb/entries/{uuid4()}", json=changed(1))
    for answer in (missing, version, change):
        assert (answer.status_code, answer.json()) == (404, {"detail": "not_found"})


async def test_the_list_and_the_queue_filter_themselves(api, clock, world):
    async with as_role(api, clock, world, "admin") as (_, admin):
        listed = await admin.get("/api/kb/entries", params={"state": "unreviewed", "q": "nginx"})
        queue = await admin.get("/api/kb/review")
    async with as_role(api, clock, world, "other_admin") as (_, other):
        hidden = await other.get("/api/kb/entries")
        empty = await other.get("/api/kb/review")

    assert [item["id"] for item in listed.json()["items"]] == [str(world["entry"])]
    assert [item["id"] for item in queue.json()["unreviewed"]] == [str(world["entry"])]
    assert hidden.json() == {"items": [], "has_more": False}
    assert empty.json() == {"unreviewed": [], "stale": [], "ready_to_promote": []}


async def test_a_search_answers_where_the_words_are(api, clock, world):
    async with as_role(api, clock, world, "operator") as (_, operator):
        found = await operator.get("/api/kb/entries", params={"q": "free"})
        listed = await operator.get("/api/kb/entries")
        read = await operator.get(f"/api/kb/entries/{world['entry']}")

    [item] = found.json()["items"]
    assert (item["id"], item["excerpt"]) == (
        str(world["entry"]),
        [{"text": "Port 80 was ", "match": False}, {"text": "free", "match": True}, {"text": ".", "match": False}],
    )
    assert [item["excerpt"] for item in listed.json()["items"]] == [None]
    assert "excerpt" not in read.json()


async def test_excerpts_are_cut_off_the_event_loop(api, clock, world, monkeypatch):
    threads = []

    def cut(*args):
        threads.append(threading.current_thread())
        return excerpt(*args)

    monkeypatch.setattr(service, "excerpt", cut)
    async with as_role(api, clock, world, "operator") as (_, operator):
        found = await operator.get("/api/kb/entries", params={"q": "free"})

    assert len(found.json()["items"]) == len(threads) == 1
    assert threading.current_thread() not in threads


@pytest.mark.parametrize(
    "params", [{"q": "x" * 201}, {"state": "pending"}, {"type": "article"}, {"page": 0}, {"group": "nope"}]
)
async def test_the_lists_query_is_checked(api, clock, world, params):
    async with as_role(api, clock, world, "owner") as (_, owner):
        answer = await owner.get("/api/kb/entries", params=params)
    assert answer.status_code == 422


@pytest.mark.parametrize(
    "fields", [{"body": CANARY + "x" * 65536}, {"title": CANARY + "x" * (201 - len(CANARY))}, {"tags": [CANARY + "!"]}]
)
async def test_no_422_echoes_what_was_sent(api, clock, world, fields):
    async with as_role(api, clock, world, "owner") as (_, owner):
        created = await owner.post("/api/kb/entries", json=new_entry(world["group"], **fields))
        change = await owner.put(f"/api/kb/entries/{world['entry']}", json=changed(2, **fields))

    for answer in (created, change):
        assert answer.status_code == 422
        assert CANARY not in answer.text


async def test_the_refusals_answer_their_details(api, clock, world):
    group, web = world["group"], str(world["web"])
    entry = f"/api/kb/entries/{world['entry']}"
    async with as_role(api, clock, world, "owner") as (_, owner):
        profile = await owner.post("/api/kb/entries", json=new_entry(group, type="server_profile", server_ids=[web]))
        cases = {
            "secret_in_tags": await owner.post("/api/kb/entries", json=new_entry(group, tags=["db", GROUP_KEY])),
            "evidence_unclosed": await owner.post(
                "/api/kb/entries", json=new_entry(group, body="Seen:\n```evidence web-1\nbind()")
            ),
            "type_not_writable": await owner.post("/api/kb/entries", json=new_entry(group, type="interaction_summary")),
            "unknown_server": await owner.post(
                "/api/kb/entries", json=new_entry(group, server_ids=[str(world["far"])])
            ),
            "platform_entry_has_servers": await owner.post("/api/kb/entries", json=new_entry(None, server_ids=[web])),
            "profile_needs_one_server": await owner.post(
                "/api/kb/entries", json=new_entry(group, type="server_profile", server_ids=[])
            ),
            "version_conflict": await owner.put(entry, json=changed(1)),
        }
        exists = await owner.post("/api/kb/entries", json=new_entry(group, type="server_profile", server_ids=[web]))
        verify_old = await owner.post(f"{entry}/verify", json={"version": 1})
        restore_current = await owner.post(f"{entry}/restore", json={"version": 2, "base_version": 2})
        secret_like = await owner.post(
            "/api/kb/entries", json=new_entry(group, body=f"The key {GROUP_KEY}\npassword=hunter2hunter2")
        )
        use_door(refusing_door())
        try:
            unavailable = await owner.post("/api/kb/entries", json=new_entry(group))
        finally:
            use_door(None)

    for reason, answer in cases.items():
        assert (answer.status_code, answer.json()) == (409 if reason == "version_conflict" else 422, {"detail": reason})
    assert profile.status_code == 201, profile.text
    assert (exists.status_code, exists.json()) == (
        409,
        {"detail": {"reason": "profile_exists", "entry_id": profile.json()["id"]}},
    )
    for answer in (verify_old, restore_current):
        assert (answer.status_code, answer.json()) == (409, {"detail": "version_conflict"})
    assert (secret_like.status_code, secret_like.json()) == (
        422,
        {
            "detail": {
                "reason": "secret_like",
                "title": "Nginx will not start",
                "body": "The key [REDACTED:GROUP_KEY]\npassword=hunter2hunter2",
                "findings": [{"field": "body", "kind": "assignment", "start": 38, "end": 52}],
            }
        },
    )
    assert (unavailable.status_code, unavailable.json()) == (503, {"detail": "redaction_unavailable"})
    assert len(await events(KB_ENTRY_CREATED)) == 2  # the fixture's entry and the profile


async def test_a_save_answers_the_markers_written(api, clock, world):
    async with as_role(api, clock, world, "admin") as (_, admin):
        created = await admin.post(
            "/api/kb/entries", json=new_entry(world["group"], body=f"The key {GROUP_KEY} was fine.")
        )
        change = await admin.put(f"/api/kb/entries/{world['entry']}", json=changed(2, body="Nothing secret."))

    assert created.status_code == 201, created.text
    saved = created.json()
    assert set(saved) == set(SavedOut.model_fields)
    assert (saved["markers"], saved["body"], saved["redacted"]) == (
        ["GROUP_KEY"],
        "The key [REDACTED:GROUP_KEY] was fine.",
        1,
    )
    assert (saved["state"], saved["author_name"], saved["can_manage"]) == ("verified", "admin", True)
    assert (change.status_code, change.json()["markers"], change.json()["current_version"]) == (200, [], 3)


async def test_a_profile_answers_its_facts_as_lines(api, clock, world):
    async with as_role(api, clock, world, "operator") as (_, operator):
        await monitored(world["group"], "app-1")
        assert await facts.run_pass() == 1
        [listed] = (await operator.get("/api/kb/entries", params={"type": "server_profile"})).json()["items"]
        profile = (await operator.get(f"/api/kb/entries/{listed['id']}")).json()
        resolution = (await operator.get(f"/api/kb/entries/{world['entry']}")).json()

    assert (profile["title"], profile["body"], profile["state"]) == ("app-1", "", "platform")
    shown = profile["facts"]
    assert set(shown) == {"lines", "at", "refreshed_at", "out_of_date"}
    assert shown["lines"][:2] == [
        {"label": "OS", "value": "Debian GNU/Linux 12 (bookworm)"},
        {"label": "Kernel", "value": "6.8.0-149-generic"},
    ]
    assert datetime.fromisoformat(shown["at"]) == SEEN
    assert datetime.fromisoformat(shown["refreshed_at"]).tzinfo is not None
    assert "facts" not in listed
    assert (resolution["facts"], resolution["facts_out_of_date"]) == (None, False)


async def test_an_entry_answers_how_often_it_worked_and_the_commands_behind_it(api, clock, world):
    async with as_role(api, clock, world, "admin") as (user, admin):
        path = f"/api/kb/entries/{world['entry']}"
        before = (await admin.get(path)).json()
        session = (await agent_author(user)).session
        execution_id, event = await ran(user, session.id, world["server"], "nginx -t")
        await link_commands(world["entry"], execution_id, version=2)
        await make_worked(world["entry"], session.id, world["server"], version=2)
        [listed] = (await admin.get("/api/kb/entries")).json()["items"]
        read = (await admin.get(path)).json()
        verified = (await admin.post(f"{path}/verify", json={"version": 2})).json()

    assert (before["worked_count"], before["worked"], before["commands"]) == (0, [], [])
    assert before["agent_session"] is None
    assert listed["worked_count"] == read["worked_count"] == verified["worked_count"] == 1
    for entry in (listed, verified):
        assert not {"worked", "commands", "agent_session"} & set(entry)
    [worked] = read["worked"]
    assert datetime.fromisoformat(worked.pop("at")).tzinfo is not None
    assert worked == {
        "version": 2,
        "evidence": "The page answers 200 again.",
        "server": "web-1",
        "group": "kb routes",
        "profile_name": "probe",
        "agent_session_id": str(session.id),
    }
    [command] = read["commands"]
    assert datetime.fromisoformat(command.pop("finished_at")).tzinfo is not None
    assert command == {
        "execution_id": str(execution_id),
        "server": "web-1",
        "command": "nginx -t",
        "exit_status": 0,
        "error": None,
        "timed_out": False,
        "linked_version": 2,
        "audit_event": event.seq,
    }


async def test_an_entry_opens_without_its_commands_text_while_the_vault_is_down(api, clock, world):
    async with as_role(api, clock, world, "operator") as (user, reader):
        session = (await agent_author(user)).session
        execution_id, _ = await ran(user, session.id, world["server"], f"login '{GROUP_KEY}'")
        await link_commands(world["entry"], execution_id, version=2)
        use_door(refusing_door())
        answer = await reader.get(f"/api/kb/entries/{world['entry']}")

    assert answer.status_code == 200, answer.text
    assert answer.json()["body"] == "Port 80 was free."
    assert [(c["execution_id"], c["command"]) for c in answer.json()["commands"]] == [(str(execution_id), None)]
    assert GROUP_KEY not in answer.text


async def test_a_summary_names_its_session(api, clock, world):
    async with as_role(api, clock, world, "operator") as (user, reader):
        summary = await make_summary(user, [world["group"]])
        ended_at = await as_owner(
            "UPDATE agent_sessions SET ended_at = now() WHERE id = :id RETURNING ended_at",
            {"id": summary.agent_session_id},
        )
        read = (await reader.get(f"/api/kb/entries/{summary.id}")).json()

    session = read["agent_session"]
    assert datetime.fromisoformat(session.pop("ended_at")) == ended_at
    assert session == {"id": str(summary.agent_session_id), "title": "How are the servers?"}


@pytest.mark.parametrize(("seconds", "out_of_date"), [(0, False), (1, True)])
async def test_facts_are_out_of_date_more_than_three_days_after_the_server_told_them(
    api, clock, world, seconds, out_of_date
):
    async with as_role(api, clock, world, "operator") as (_, operator):
        server = await monitored(world["group"], "app-1")
        await checked(server.id, clock.now - timedelta(days=3, seconds=seconds))
        await facts.run_pass()
        [listed] = (await operator.get("/api/kb/entries", params={"type": "server_profile"})).json()["items"]
        profile = (await operator.get(f"/api/kb/entries/{listed['id']}")).json()

    assert listed["facts_out_of_date"] is profile["facts_out_of_date"] is out_of_date
    assert profile["facts"]["out_of_date"] is out_of_date


async def test_verifying_a_profile_answers_the_entry_without_its_notes_and_facts(api, clock, world):
    async with as_role(api, clock, world, "admin") as (_, admin):
        server = await monitored(world["group"], "app-1")
        new = new_entry(world["group"], type="server_profile", server_ids=[str(server.id)])
        profile = (await admin.post("/api/kb/entries", json=new)).json()
        await facts.run_pass()
        verified = await admin.post(f"/api/kb/entries/{profile['id']}/verify", json={"version": 1})

    assert verified.status_code == 200, verified.text
    assert set(verified.json()) == set(EntryOut.model_fields)
