"""POST /api/kb/entries with `promoted_from`: a person who manages a resolution that worked twice makes a runbook from
it, once. The two link to each other for those who may read both, and the resolution stays as it is."""

import asyncio
from uuid import uuid4

import pytest
from auth_helpers import add_grant, events, make_group, make_server, make_user
from conftest import owner_session
from fastapi import HTTPException
from kb_helpers import agent_author, draft, make_worked, person_author, save_as
from secrets_helpers import person
from sqlalchemy import func, select

from app.kb import service
from app.kb.actions import KB_ENTRY_CHANGED, KB_ENTRY_CREATED
from app.kb.models import KbEntry

ENTRIES = "/api/kb/entries"
CANARY = "kb-canary-6f1d0c"


@pytest.fixture
async def world(api, clock):
    """A group with a server and its Admin, another group, and an agent's resolution that worked in two sessions."""
    group = await make_group("kb promotion")
    web = await make_server(group.id, "web-1")
    other = await make_group("kb elsewhere")
    author, _ = await make_user(email="author@example.com", name="Author", platform_role=None)
    await add_grant(author.id, group.id, "admin")
    world = {"group": group.id, "server": web, "other": other.id, "author": author}
    return world | {"resolution": await worked_entry(world, 2)}


async def worked_entry(world, times: int, type: str = "resolution"):
    """The ID of a new entry of the group, written by an agent, that worked in so many sessions."""
    agent = await agent_author(world["author"])
    entry_id = (await save_as(agent, service.create, world["group"], type, draft())).entry.id
    for _ in range(times):
        await make_worked(entry_id, (await agent_author(world["author"])).session.id, world["server"])
    return entry_id


def member(api, clock, name: str, platform_role: str | None = None):
    """A signed-in browser of a new person."""
    return person(api, clock, f"{name}@example.com", platform_role)


def runbook(group_id, source_id, **fields) -> dict:
    return {
        "group_id": None if group_id is None else str(group_id),
        "type": "runbook",
        "title": "Free port 80 for nginx",
        "body": "Stop what holds port 80, then start nginx.",
        "promoted_from": str(source_id),
    } | fields


async def runbooks() -> int:
    async with owner_session() as db:
        return await db.scalar(select(func.count()).select_from(KbEntry).where(KbEntry.type == "runbook"))


async def test_an_admin_promotes_a_resolution_that_worked_twice(api, clock, world):
    path = f"{ENTRIES}/{world['resolution']}"
    async with member(api, clock, "ada") as (ada, admin):
        await add_grant(ada.id, world["group"], "admin")
        before = (await admin.get(path)).json()
        clock.advance(minutes=1)
        created = await admin.post(ENTRIES, json=runbook(world["group"], world["resolution"]))
        made = (await admin.get(f"{ENTRIES}/{created.json()['id']}")).json()
        after = (await admin.get(path)).json()
        waiting = (await admin.get("/api/kb/review")).json()["ready_to_promote"]

    assert created.status_code == 201, created.text
    assert (made["type"], made["state"], made["author_name"], made["current_version"]) == (
        "runbook",
        "verified",
        "ada",
        1,
    )
    source = {"id": str(world["resolution"]), "title": "Nginx will not start"}
    assert created.json()["promoted_from"] == made["promoted_from"] == source
    assert made["promoted_to"] is None
    assert (before["promoted_from"], before["promoted_to"]) == (None, None)
    # The resolution gains the link alone: no version, no event, no other state or date.
    assert after == before | {"promoted_to": {"id": made["id"], "title": "Free port 80 for nginx"}}
    assert (after["current_version"], after["state"]) == (1, "unreviewed")
    assert await events(KB_ENTRY_CHANGED) == []
    assert waiting == []


async def test_one_that_worked_once_is_not_ready(api, clock, world):
    once = await worked_entry(world, 1)
    async with member(api, clock, "olive", "owner") as (_, owner):
        answer = await owner.post(ENTRIES, json=runbook(world["group"], once))

    assert (answer.status_code, answer.json()) == (409, {"detail": "not_ready_to_promote"})
    assert await runbooks() == 0


async def test_only_a_resolution_is_promoted(api, clock, world):
    source = await worked_entry(world, 2, type="runbook")
    async with member(api, clock, "olive", "owner") as (_, owner):
        answer = await owner.post(ENTRIES, json=runbook(world["group"], source))

    assert (answer.status_code, answer.json()) == (422, {"detail": "not_a_resolution"})
    assert await runbooks() == 1


async def test_a_resolution_is_promoted_once(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        first = await owner.post(ENTRIES, json=runbook(world["group"], world["resolution"]))
        # Refused before the text is scanned: no finding comes back for a runbook that cannot be saved.
        again = await owner.post(
            ENTRIES, json=runbook(world["group"], world["resolution"], body="password=hunter2hunter2")
        )

    assert first.status_code == 201, first.text
    assert (again.status_code, again.json()) == (409, {"detail": "already_promoted"})
    assert await runbooks() == 1


async def test_a_missing_source_is_not_found(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        answer = await owner.post(ENTRIES, json=runbook(world["group"], uuid4()))

    assert (answer.status_code, answer.json()) == (404, {"detail": "not_found"})
    assert await runbooks() == 0


@pytest.mark.parametrize(("role", "status", "detail"), [(None, 404, "not_found"), ("operator", 403, "forbidden")])
async def test_a_source_the_person_does_not_manage_is_refused(api, clock, world, role, status, detail):
    """An Admin of another group, who would save the runbook there: the resolution's group they do not see at all, or
    only as an Operator."""
    async with member(api, clock, "bea") as (bea, admin):
        await add_grant(bea.id, world["other"], "admin")
        if role is not None:
            await add_grant(bea.id, world["group"], role)
        answer = await admin.post(ENTRIES, json=runbook(world["other"], world["resolution"]))

    assert (answer.status_code, answer.json()) == (status, {"detail": detail})
    assert await runbooks() == 0


async def test_only_a_runbook_names_what_it_was_promoted_from(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        answer = await owner.post(
            ENTRIES, json=runbook(world["group"], world["resolution"], type="resolution", body=CANARY)
        )

    assert answer.status_code == 422
    # The guard and the handler both read the body, so the answer lists its error for each.
    messages = {error["msg"] for error in answer.json()["detail"]}
    assert messages == {"Value error, only a runbook is promoted from an entry"}
    assert CANARY not in answer.text


async def test_two_admins_at_once_make_one_runbook(api, clock, world):
    async with member(api, clock, "ada") as (ada, first), member(api, clock, "bob") as (bob, second):
        for admin in (ada, bob):
            await add_grant(admin.id, world["group"], "admin")
        body = runbook(world["group"], world["resolution"])
        answers = await asyncio.gather(first.post(ENTRIES, json=body), second.post(ENTRIES, json=body))

    created, refused = sorted(answers, key=lambda answer: answer.status_code)
    assert created.status_code == 201, created.text
    assert (refused.status_code, refused.json()) == (409, {"detail": "already_promoted"})
    assert await runbooks() == 1


async def test_the_table_refuses_a_second_runbook_past_the_check(world, monkeypatch):
    author = await person_author(world["author"])

    async def promote() -> service.Saved:
        return await save_as(
            author,
            lambda db, who: service.create(
                db, who, world["group"], "runbook", draft(), promoted_from=world["resolution"]
            ),
        )

    async def unchecked(*args) -> None:
        pass

    await promote()
    monkeypatch.setattr(service, "_check_promotable", unchecked)
    with pytest.raises(HTTPException) as raised:
        await promote()

    assert (raised.value.status_code, raised.value.detail) == (409, "already_promoted")
    assert await runbooks() == 1


async def test_an_owner_promotes_to_a_platform_entry(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        created = await owner.post(ENTRIES, json=runbook(None, world["resolution"]))
    assert created.status_code == 201, created.text
    made = created.json()
    assert (made["group_id"], made["promoted_from"]["id"]) == (None, str(world["resolution"]))

    async with member(api, clock, "bea") as (bea, elsewhere):
        await add_grant(bea.id, world["other"], "admin")
        read = await elsewhere.get(f"{ENTRIES}/{made['id']}")
    assert (read.status_code, read.json()["title"], read.json()["promoted_from"]) == (200, made["title"], None)


async def test_a_runbook_in_a_group_the_reader_does_not_see_is_not_named(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        created = await owner.post(ENTRIES, json=runbook(world["other"], world["resolution"]))
    assert created.status_code == 201, created.text

    async with member(api, clock, "otto") as (otto, operator):
        await add_grant(otto.id, world["group"], "operator")
        read = await operator.get(f"{ENTRIES}/{world['resolution']}")
    assert (read.status_code, read.json()["promoted_to"]) == (200, None)


async def test_a_deleted_runbook_lets_it_be_promoted_again(api, clock, world):
    path = f"{ENTRIES}/{world['resolution']}"
    async with member(api, clock, "olive", "owner") as (_, owner):
        first = (await owner.post(ENTRIES, json=runbook(world["group"], world["resolution"]))).json()
        deleted = await owner.delete(f"{ENTRIES}/{first['id']}")
        alone = await owner.get(path)
        second = await owner.post(ENTRIES, json=runbook(world["group"], world["resolution"]))
        linked = await owner.get(path)

    assert (deleted.status_code, alone.status_code, alone.json()["promoted_to"]) == (204, 200, None)
    assert second.status_code == 201, second.text
    assert linked.json()["promoted_to"]["id"] == second.json()["id"]


async def test_a_deleted_resolution_leaves_its_runbook(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        made = (await owner.post(ENTRIES, json=runbook(world["group"], world["resolution"]))).json()
        deleted = await owner.delete(f"{ENTRIES}/{world['resolution']}")
        left = await owner.get(f"{ENTRIES}/{made['id']}")

    assert (deleted.status_code, left.status_code) == (204, 200)
    del made["markers"]
    assert left.json() == made | {"promoted_from": None}


async def test_the_event_names_the_source(api, clock, world):
    async with member(api, clock, "olive", "owner") as (_, owner):
        made = (await owner.post(ENTRIES, json=runbook(world["group"], world["resolution"]))).json()

    of_the_resolution, event = await events(KB_ENTRY_CREATED)
    assert (event.target_id, event.change["type"]["after"]) == (made["id"], "runbook")
    assert event.change["promoted_from"] == {"before": None, "after": str(world["resolution"])}
    assert "promoted_from" not in of_the_resolution.change
