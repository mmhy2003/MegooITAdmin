from uuid import uuid4

from auth_helpers import add_grant, events, make_group, signed_in

from app.core.db import SessionLocal
from app.inventory.models import ServerGroup

OWNER = "owner@example.com"
DEFAULT = {"destructive_approval": "two_approvers_with_codes", "own_session_approvals": True}
CHANGED = {"destructive_approval": "one_with_code", "own_session_approvals": False}


def url(group_id) -> str:
    return f"/api/server-groups/{group_id}/approval-policy"


async def test_a_new_group_needs_two_approvers_with_codes_and_counts_own_session_approvals(api, clock):
    group = await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        response = await owner_client.get(url(group.id))

    assert (response.status_code, response.json()) == (200, DEFAULT)


async def test_the_owner_changes_the_policy_and_it_is_recorded(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (owner, owner_client):
        response = await owner_client.put(url(group.id), json=CHANGED)
        read = await owner_client.get(url(group.id))

    assert (response.status_code, response.json()) == (200, CHANGED)
    assert read.json() == CHANGED
    (changed,) = await events("server_group.approval_policy_changed")
    assert (changed.actor_id, changed.result, changed.mfa) == (str(owner.id), "success", True)
    target = (changed.target_type, changed.target_id, changed.target_name)
    assert target == ("server_group", str(group.id), "production")
    assert changed.change == {
        "destructive_approval": {"before": "two_approvers_with_codes", "after": "one_with_code"},
        "own_session_approvals": {"before": True, "after": False},
    }
    async with SessionLocal() as db:
        stored = await db.get(ServerGroup, group.id)
        assert (stored.destructive_approval, stored.own_session_approvals) == ("one_with_code", False)


async def test_the_same_policy_again_gets_409_no_change(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        response = await owner_client.put(url(group.id), json=DEFAULT)

    assert (response.status_code, response.json()) == (409, {"detail": "no_change"})
    assert await events("server_group.approval_policy_changed") == []


async def test_a_bad_value_gets_422(api, clock):
    group = await make_group("production")
    bodies = [
        DEFAULT | {"destructive_approval": "one_approver"},
        DEFAULT | {"own_session_approvals": "sometimes"},
        {"destructive_approval": "two_approvers"},
        DEFAULT | {"extra": True},
    ]
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        for body in bodies:
            response = await owner_client.put(url(group.id), json=body)
            assert response.status_code == 422, (body, response.text)

    assert await events("server_group.approval_policy_changed") == []


async def test_an_unknown_group_gets_404(api, clock):
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        read = await owner_client.get(url(uuid4()))
        written = await owner_client.put(url(uuid4()), json=CHANGED)

    assert (read.status_code, read.json()) == (404, {"detail": "not_found"})
    assert (written.status_code, written.json()) == (404, {"detail": "not_found"})


async def test_an_admin_of_the_group_reads_but_may_not_change_it(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, "ada@example.com") as (admin, admin_client):
        await add_grant(admin.id, group.id, "admin")
        read = await admin_client.get(url(group.id))
        written = await admin_client.put(url(group.id), json=CHANGED)

    assert (read.status_code, read.json()) == (200, DEFAULT)
    assert (written.status_code, written.json()) == (403, {"detail": "forbidden"})
    (denied,) = await events("access.denied")
    route = "PUT /api/server-groups/{group_id}/approval-policy"
    assert (denied.actor_id, denied.result_detail) == (str(admin.id), {"required": "owner", "route": route})
    assert await events("server_group.approval_policy_changed") == []


async def test_a_person_who_does_not_see_the_group_gets_404_and_403(api, clock):
    group = await make_group("production")
    other = await make_group("staging")
    async with signed_in(api, clock, "ada@example.com") as (admin, admin_client):
        await add_grant(admin.id, other.id, "admin")
        read = await admin_client.get(url(group.id))
        written = await admin_client.put(url(group.id), json=CHANGED)

    assert (read.status_code, read.json()) == (404, {"detail": "not_found"})
    assert (written.status_code, written.json()) == (403, {"detail": "forbidden"})
    assert await events("server_group.approval_policy_changed") == []
