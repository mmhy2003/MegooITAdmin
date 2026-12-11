from uuid import uuid4

from agents_helpers import make_profile
from auth_helpers import add_grant, events, make_group, signed_in

PROFILES = "/api/agent-profiles"


def url(group_id) -> str:
    return f"/api/server-groups/{group_id}/agent-profiles"


def allowed(answer) -> dict[str, bool]:
    return {p["name"]: p["allowed"] for p in answer.json()["profiles"]}


async def test_a_new_group_allows_every_profile(api, clock):
    beta = await make_profile("beta", model="openai/gpt-4o-mini")
    alpha = await make_profile("Alpha")
    group = await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.get(url(group.id))

    assert response.status_code == 200, response.text
    assert response.json() == {
        "rule": "all",
        "profiles": [
            {"id": str(alpha), "name": "Alpha", "model": "openai/megoo-stub", "allowed": True},
            {"id": str(beta), "name": "beta", "model": "openai/gpt-4o-mini", "allowed": True},
        ],
    }


async def test_listed_allows_only_the_ticked_profiles(api, clock):
    trusted = await make_profile("trusted")
    await make_profile("other")
    group = await make_group("production")
    body = {"rule": "listed", "profile_ids": [str(trusted)]}
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        put = await client.put(url(group.id), json=body)
        got = await client.get(url(group.id))
        again = await client.put(url(group.id), json=body)

    assert put.status_code == 200, put.text
    assert put.json() == got.json()
    assert got.json()["rule"] == "listed"
    assert allowed(got) == {"other": False, "trusted": True}
    assert (again.status_code, again.json()) == (409, {"detail": "no_change"})
    (changed,) = await events("server_group.agent_profiles_changed")
    assert (changed.actor_id, changed.target_type, changed.target_id, changed.target_name) == (
        str(owner.id),
        "server_group",
        str(group.id),
        "production",
    )
    assert changed.change == {
        "rule": {"before": "all", "after": "listed"},
        "profile_ids": {"before": [], "after": [str(trusted)]},
    }


async def test_a_new_profile_is_not_allowed_in_a_listed_group_until_ticked(api, clock):
    first = await make_profile("first")
    group = await make_group("production")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(url(group.id), json={"rule": "listed", "profile_ids": [str(first)]})
        late = await make_profile("late")
        before = await client.get(url(group.id))
        ticked = await client.put(url(group.id), json={"rule": "listed", "profile_ids": [str(late), str(first)]})

    assert allowed(before) == {"first": True, "late": False}
    assert allowed(ticked) == {"first": True, "late": True}
    second = (await events("server_group.agent_profiles_changed"))[1]
    assert second.change == {
        "profile_ids": {"before": [str(first)], "after": sorted([str(first), str(late)])},
    }


async def test_back_to_all_empties_the_list_and_the_body_is_checked(api, clock):
    profile = await make_profile("trusted")
    await make_profile("other")
    group = await make_group("production")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(url(group.id), json={"rule": "listed", "profile_ids": [str(profile)]})
        back = await client.put(url(group.id), json={"rule": "all"})
        listed_empty = await client.put(url(group.id), json={"rule": "listed", "profile_ids": []})
        all_with_ids = await client.put(url(group.id), json={"rule": "all", "profile_ids": [str(profile)]})
        unknown = await client.put(url(group.id), json={"rule": "listed", "profile_ids": [str(uuid4())]})
        missing_put = await client.put(url(uuid4()), json={"rule": "all"})
        missing_get = await client.get(url(uuid4()))
        final = await client.get(url(group.id))

    assert back.status_code == 200, back.text
    assert back.json()["rule"] == "all" and allowed(back) == {"other": True, "trusted": True}
    # Nothing was left ticked: listed with none closes the group to every profile.
    assert allowed(listed_empty) == {"other": False, "trusted": False}
    assert all_with_ids.status_code == 422
    assert (unknown.status_code, unknown.json()) == (422, {"detail": "unknown_profile"})
    assert [(r.status_code, r.json()) for r in (missing_put, missing_get)] == [(404, {"detail": "not_found"})] * 2
    assert final.json()["rule"] == "listed" and allowed(final) == {"other": False, "trusted": False}
    assert [e.change for e in await events("server_group.agent_profiles_changed")] == [
        {"rule": {"before": "all", "after": "listed"}, "profile_ids": {"before": [], "after": [str(profile)]}},
        {"rule": {"before": "listed", "after": "all"}, "profile_ids": {"before": [str(profile)], "after": []}},
        {"rule": {"before": "all", "after": "listed"}},
    ]


async def test_deleting_a_profile_takes_it_off_the_list_and_groups_allowed_follows(api, clock):
    doomed = await make_profile("doomed")
    kept = await make_profile("kept")
    production = await make_group("production")
    await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(url(production.id), json={"rule": "listed", "profile_ids": [str(doomed), str(kept)]})
        counts_before = {p["name"]: p["groups_allowed"] for p in (await client.get(PROFILES)).json()}
        await client.put(url(production.id), json={"rule": "listed", "profile_ids": [str(doomed)]})
        counts_after = {p["name"]: p["groups_allowed"] for p in (await client.get(PROFILES)).json()}
        await client.delete(f"{PROFILES}/{doomed}")
        got = await client.get(url(production.id))
        put_again = await client.put(url(production.id), json={"rule": "listed", "profile_ids": []})

    assert counts_before == {"doomed": 2, "kept": 2}
    assert counts_after == {"doomed": 2, "kept": 1}
    assert got.json() == {
        "rule": "listed",
        "profiles": [{"id": str(kept), "name": "kept", "model": "openai/megoo-stub", "allowed": False}],
    }
    # The deleted profile's row went with it: the list is already empty.
    assert (put_again.status_code, put_again.json()) == (409, {"detail": "no_change"})


async def test_an_admin_of_the_group_gets_403(api, clock):
    profile = await make_profile("guarded")
    group = await make_group("staging")
    async with signed_in(api, clock, "ada@example.com") as (ada, client):
        await add_grant(ada.id, group.id, "admin")
        got = await client.get(url(group.id))
        put = await client.put(url(group.id), json={"rule": "listed", "profile_ids": [str(profile)]})

    assert [(r.status_code, r.json()) for r in (got, put)] == [(403, {"detail": "forbidden"})] * 2
    assert await events("server_group.agent_profiles_changed") == []
