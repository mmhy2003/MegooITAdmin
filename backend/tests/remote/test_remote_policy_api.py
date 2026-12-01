from uuid import uuid4

from auth_helpers import add_grant, events, make_group, signed_in

from app.core.db import SessionLocal
from app.inventory.models import ServerGroup

OWNER = "owner@example.com"
DEFAULT = {
    "require_reason": False,
    "require_second_factor": False,
    "hours": None,
    "idle_minutes": 15,
    "recording_days": 90,
    "file_transfer": False,
    "desktop_clipboard": False,
    "desktop_drive": False,
}
OFFICE = {"days": [1, 2, 3, 4, 5], "from": "08:00", "to": "18:00", "time_zone": "Africa/Cairo"}
STRICT = {
    "require_reason": True,
    "require_second_factor": True,
    "hours": OFFICE,
    "idle_minutes": 30,
    "recording_days": 30,
    "file_transfer": False,
    "desktop_clipboard": False,
    "desktop_drive": False,
}


def url(group_id) -> str:
    return f"/api/server-groups/{group_id}/session-policy"


def policies(response) -> dict[str, dict]:
    assert response.status_code == 200, response.text
    return {group["name"]: group["session_policy"] for group in response.json()}


async def test_every_group_has_the_default_policy(api, clock):
    await make_group("staging")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        listed = await owner_client.get("/api/server-groups")

    assert policies(listed) == {"staging": DEFAULT}


async def test_the_owner_sets_a_policy_and_it_is_recorded(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (owner, owner_client):
        response = await owner_client.put(url(group.id), json=STRICT)
        listed = await owner_client.get("/api/server-groups")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["id"], body["session_policy"], body["can_manage"]) == (str(group.id), STRICT, True)
    assert (body["member_count"], body["server_count"]) == (0, 0)
    assert policies(listed) == {"production": STRICT}
    (changed,) = await events("server_group.session_policy_changed")
    assert (changed.actor_id, changed.result, changed.mfa) == (str(owner.id), "success", True)
    target = (changed.target_type, changed.target_id, changed.target_name)
    assert target == ("server_group", str(group.id), "production")
    assert changed.change == {
        "require_reason": {"before": False, "after": True},
        "require_second_factor": {"before": False, "after": True},
        "hours": {"before": None, "after": OFFICE},
        "idle_minutes": {"before": 15, "after": 30},
        "recording_days": {"before": 90, "after": 30},
    }
    async with SessionLocal() as db:
        assert (await db.get(ServerGroup, group.id)).session_recording_days == 30


async def test_the_owner_switches_file_transfer_on(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        response = await owner_client.put(url(group.id), json=DEFAULT | {"file_transfer": True})

    assert response.status_code == 200, response.text
    assert response.json()["session_policy"]["file_transfer"] is True
    (changed,) = await events("server_group.session_policy_changed")
    assert changed.change == {"file_transfer": {"before": False, "after": True}}
    async with SessionLocal() as db:
        assert (await db.get(ServerGroup, group.id)).session_file_transfer is True


async def test_the_owner_switches_the_desktop_clipboard_and_drive_on(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        response = await owner_client.put(
            url(group.id), json=DEFAULT | {"desktop_clipboard": True, "desktop_drive": True}
        )
        listed = await owner_client.get("/api/server-groups")

    assert response.status_code == 200, response.text
    switched = DEFAULT | {"desktop_clipboard": True, "desktop_drive": True}
    assert response.json()["session_policy"] == switched
    assert policies(listed) == {"production": switched}
    (changed,) = await events("server_group.session_policy_changed")
    assert changed.change == {
        "desktop_clipboard": {"before": False, "after": True},
        "desktop_drive": {"before": False, "after": True},
    }
    async with SessionLocal() as db:
        stored = await db.get(ServerGroup, group.id)
        assert (stored.session_desktop_clipboard, stored.session_desktop_drive) == (True, True)


async def test_recording_days_outside_1_to_3650_get_422(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        for days in (0, 3651):
            response = await owner_client.put(url(group.id), json=DEFAULT | {"recording_days": days})
            assert response.status_code == 422, (days, response.text)

    assert await events("server_group.session_policy_changed") == []


async def test_the_same_policy_again_gets_409_no_change(api, clock):
    group = await make_group("production")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        first = await owner_client.put(url(group.id), json=STRICT)
        again = await owner_client.put(url(group.id), json=STRICT | {"hours": OFFICE | {"days": [5, 4, 3, 2, 1, 1]}})

    assert first.status_code == 200, first.text
    assert (again.status_code, again.json()) == (409, {"detail": "no_change"})
    assert len(await events("server_group.session_policy_changed")) == 1


async def test_unusable_hours_get_422_with_the_problem(api, clock):
    group = await make_group("production")
    cases = {
        "no_days": OFFICE | {"days": []},
        "same_times": OFFICE | {"to": "08:00"},
        "unknown_time_zone": OFFICE | {"time_zone": "Mars/Olympus"},
    }
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        for problem, hours in cases.items():
            response = await owner_client.put(url(group.id), json=DEFAULT | {"hours": hours})
            assert (response.status_code, response.json()) == (422, {"detail": problem})
        idle = await owner_client.put(url(group.id), json=DEFAULT | {"idle_minutes": 0})

    assert idle.status_code == 422
    assert await events("server_group.session_policy_changed") == []


async def test_an_unknown_group_gets_404(api, clock):
    async with signed_in(api, clock, OWNER, "owner") as (_, owner_client):
        response = await owner_client.put(url(uuid4()), json=STRICT)

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_only_the_owner_sets_a_policy(api, clock):
    group = await make_group("production")
    async with (
        signed_in(api, clock, "ada@example.com") as (admin, admin_client),
        signed_in(api, clock, "aud@example.com", "auditor") as (auditor, auditor_client),
    ):
        await add_grant(admin.id, group.id, "admin")

        as_admin = await admin_client.put(url(group.id), json=STRICT)
        as_auditor = await auditor_client.put(url(group.id), json=STRICT)

    assert (as_admin.status_code, as_admin.json()) == (403, {"detail": "forbidden"})
    assert (as_auditor.status_code, as_auditor.json()) == (403, {"detail": "forbidden"})
    route = "PUT /api/server-groups/{group_id}/session-policy"
    denied = await events("access.denied")
    assert [(e.actor_id, e.result_detail) for e in denied] == [
        (str(admin.id), {"required": "owner", "route": route}),
        (str(auditor.id), {"required": "owner", "route": route}),
    ]
    assert await events("server_group.session_policy_changed") == []
