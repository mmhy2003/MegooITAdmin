"""/api/audit/views: a person saves the filters of an Audit view under a name, for themselves or for everyone, and
replaces and deletes the views they may change."""

from uuid import uuid4

import pytest
from auth_helpers import events, signed_in

from app.audit import AuditSavedView
from app.core.db import SessionLocal

OWNER = "owner@example.com"
ADA = "ada@example.com"
BEN = "ben@example.com"
ROUTE = "/api/audit/views"
FILTERS = {"range": "7d", "result": "failure"}


def view(**kw) -> dict:
    """A body of a Timeline view of the failures of the last 7 days."""
    return {"name": "Failures", "view": "timeline", "filters": FILTERS} | kw


def names(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [v["name"] for v in response.json()]


async def saved(client, body: dict) -> dict:
    response = await client.post(ROUTE, json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_person_saves_a_view_and_lists_it(api, clock):
    async with signed_in(api, clock, ADA) as (_, client):
        response = await client.post(ROUTE, json=view(name=" Failures "))
        listed = await client.get(ROUTE)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"id", "name", "shared", "owner_name", "is_mine", "can_edit", "view", "filters", "updated_at"}
    assert (body["name"], body["shared"], body["owner_name"], body["view"]) == ("Failures", False, "ada", "timeline")
    assert (body["is_mine"], body["can_edit"]) == (True, True)
    assert body["filters"] == FILTERS
    assert body["updated_at"]
    assert listed.json() == [body]


async def test_a_private_view_is_nobody_elses(api, clock):
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner_client),
        signed_in(api, clock, ADA) as (_, ada_client),
        signed_in(api, clock, BEN) as (_, ben_client),
    ):
        await saved(ada_client, view())
        as_owner, as_ben = await owner_client.get(ROUTE), await ben_client.get(ROUTE)

    assert names(as_owner) == [] and names(as_ben) == []


async def test_a_shared_view_is_listed_to_everyone_by_name(api, clock):
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner_client),
        signed_in(api, clock, ADA) as (_, ada_client),
        signed_in(api, clock, BEN) as (_, ben_client),
    ):
        await saved(ada_client, view(name="zeta", shared=True))
        await saved(ben_client, view(name="Alpha"))
        as_ben, as_owner = await ben_client.get(ROUTE), await owner_client.get(ROUTE)

    assert names(as_ben) == ["Alpha", "zeta"]  # by name without regard to case
    shared = as_ben.json()[1]
    assert (shared["owner_name"], shared["is_mine"], shared["can_edit"]) == ("ada", False, False)
    assert [(v["name"], v["is_mine"], v["can_edit"]) for v in as_owner.json()] == [("zeta", False, True)]


async def test_the_owner_replaces_and_deletes_a_shared_view_and_others_get_403(api, clock):
    async with (
        signed_in(api, clock, OWNER, "owner") as (owner, owner_client),
        signed_in(api, clock, ADA) as (_, ada_client),
        signed_in(api, clock, BEN) as (_, ben_client),
        signed_in(api, clock, "auditor@example.com", "auditor") as (_, auditor_client),
    ):
        shared = await saved(ada_client, view(shared=True))
        url = f"{ROUTE}/{shared['id']}"
        refused = [
            await client.put(url, json=view(name="Mine now", shared=True)) for client in (ben_client, auditor_client)
        ] + [await client.delete(url) for client in (ben_client, auditor_client)]
        replaced = await owner_client.put(url, json=view(name="Kept", shared=True))
        deleted = await owner_client.delete(url)
        left = await ada_client.get(ROUTE)

    assert [(r.status_code, r.json()) for r in refused] == [(403, {"detail": "forbidden"})] * 4
    assert replaced.status_code == 200, replaced.text
    assert (replaced.json()["owner_name"], replaced.json()["is_mine"], replaced.json()["can_edit"]) == (
        "ada", False, True
    )
    assert (deleted.status_code, deleted.content) == (204, b"")
    assert names(left) == []
    (updated,), (removed,) = await events("audit_view.updated"), await events("audit_view.deleted")
    assert updated.actor_id == removed.actor_id == str(owner.id)


async def test_a_missing_view_and_a_private_view_of_another_answer_404(api, clock):
    async with (
        signed_in(api, clock, OWNER, "owner") as (_, owner_client),
        signed_in(api, clock, ADA) as (_, ada_client),
    ):
        private = await saved(ada_client, view())
        answers = []
        for view_id in (private["id"], str(uuid4())):
            answers.append(await owner_client.put(f"{ROUTE}/{view_id}", json=view(name="Taken")))
            answers.append(await owner_client.delete(f"{ROUTE}/{view_id}"))

    assert [(a.status_code, a.json()) for a in answers] == [(404, {"detail": "not_found"})] * 4
    assert await events("audit_view.updated") == [] and await events("audit_view.deleted") == []


async def test_the_name_is_unique_per_owner_without_regard_to_case(api, clock):
    async with (
        signed_in(api, clock, ADA) as (_, ada_client),
        signed_in(api, clock, BEN) as (_, ben_client),
    ):
        first = await saved(ada_client, view(name="Failures"))
        other = await saved(ada_client, view(name="Other"))
        clash = await ada_client.post(ROUTE, json=view(name="  FAILURES "))
        renamed = await ada_client.put(f"{ROUTE}/{other['id']}", json=view(name="failures"))
        own_name = await ada_client.put(f"{ROUTE}/{first['id']}", json=view(name="FAILURES"))
        bens = await ben_client.post(ROUTE, json=view(name="Failures"))

    assert (clash.status_code, clash.json()) == (409, {"detail": "view_name_taken"})
    assert (renamed.status_code, renamed.json()) == (409, {"detail": "view_name_taken"})
    assert own_name.status_code == 200, own_name.text  # its own name in another case is no clash
    assert bens.status_code == 200, bens.text


async def test_the_101st_view_is_refused(api, clock):
    async with signed_in(api, clock, ADA) as (ada, client):
        async with SessionLocal() as session:
            session.add_all(
                AuditSavedView(owner_id=ada.id, name=f"View {n}", view="timeline", filters=FILTERS)
                for n in range(100)
            )
            await session.commit()
        refused = await client.post(ROUTE, json=view(name="One more"))

    assert (refused.status_code, refused.json()) == (409, {"detail": "too_many_views"})
    assert await events("audit_view.created") == []


async def test_a_put_that_changes_nothing_answers_409_no_change(api, clock):
    async with signed_in(api, clock, ADA) as (_, client):
        first = await saved(client, view())
        same = await client.put(f"{ROUTE}/{first['id']}", json=view(name=" Failures "))

    assert (same.status_code, same.json()) == (409, {"detail": "no_change"})
    assert await events("audit_view.updated") == []


async def test_saving_replacing_and_deleting_record_events_with_the_change(api, clock):
    async with signed_in(api, clock, ADA) as (ada, client):
        first = await saved(client, view(shared=True))
        replaced = await client.put(
            f"{ROUTE}/{first['id']}",
            json=view(shared=True, view="approvals", filters={"range": "1h", "outcome": "rejected"}),
        )
        deleted = await client.delete(f"{ROUTE}/{first['id']}")
        again = await client.delete(f"{ROUTE}/{first['id']}")

    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["updated_at"] > first["updated_at"]
    assert (deleted.status_code, deleted.content) == (204, b"")
    assert (again.status_code, again.json()) == (404, {"detail": "not_found"})
    (created,), (updated,), (removed,) = (
        await events("audit_view.created"), await events("audit_view.updated"), await events("audit_view.deleted")
    )
    for event in (created, updated, removed):
        assert (event.actor_id, event.result, event.mfa) == (str(ada.id), "success", True)
        assert (event.target_type, event.target_id, event.target_name) == ("audit_view", first["id"], "Failures")
    assert created.change == {
        "name": {"before": None, "after": "Failures"},
        "shared": {"before": None, "after": True},
        "view": {"before": None, "after": "timeline"},
        "filters": {"before": None, "after": FILTERS},
    }
    after = {"range": "1h", "outcome": "rejected"}
    assert updated.change == {
        "view": {"before": "timeline", "after": "approvals"},
        "filters": {"before": FILTERS, "after": after},
    }
    assert removed.change == {
        "name": {"before": "Failures", "after": None},
        "shared": {"before": True, "after": None},
        "view": {"before": "approvals", "after": None},
        "filters": {"before": after, "after": None},
    }


async def test_a_relative_range_is_saved_by_its_name_and_a_custom_one_by_its_instants(api, clock):
    since, until = "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"
    person = str(uuid4())
    async with signed_in(api, clock, ADA) as (_, client):
        relative = await saved(client, view(name="Hour", filters={"range": "1h", "since": since, "until": until}))
        week = await saved(client, view(name="Week", filters={"since": since, "for": person, "q": "rm -rf"}))
        custom = await saved(client, view(name="Custom", filters={"range": "custom", "since": since, "until": until}))

    assert relative["filters"] == {"range": "1h"}
    assert week["filters"] == {"range": "7d", "for": person, "q": "rm -rf"}
    assert custom["filters"] == {"range": "custom", "since": since, "until": until}


@pytest.mark.parametrize(
    "body",
    [
        view(filters={"colour": "pink"}),
        view(filters={"range": "month"}),
        view(filters={"result": "maybe"}),
        view(filters={"category": "nope"}),
        view(filters={"actor": "robot"}),
        view(filters={"outcome": "blocked"}),
        view(view="sessions"),
        view(name="x" * 81),
        view(name="   "),
        view(extra=True),
    ],
    ids=["unknown-filter", "bad-range", "bad-result", "bad-category", "bad-actor", "bad-outcome", "bad-view",
         "81-name", "blank-name", "extra-field"],
)
async def test_invalid_bodies_answer_422(api, clock, body):
    async with signed_in(api, clock, ADA) as (_, client):
        response = await client.post(ROUTE, json=body)

    assert response.status_code == 422, response.text
    assert await events("audit_view.created") == []
