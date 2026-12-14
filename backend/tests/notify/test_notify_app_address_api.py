import pytest
from auth_helpers import add_grant, events, make_group, signed_in
from sqlalchemy import select

from app.notify.models import NotificationSettings
from conftest import owner_session

pytestmark = pytest.mark.usefixtures("clean_alerts")

URL = "/api/notifications/app-address"


async def saved_app_url() -> str | None:
    async with owner_session() as session:
        return await session.scalar(select(NotificationSettings.app_url).where(NotificationSettings.id == 1))


async def test_get_answers_null_until_one_is_saved(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.get(URL)

    assert (response.status_code, response.json()) == (200, {"app_url": None})


async def test_put_saves_it_and_records_the_change(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        put = await client.put(URL, json={"app_url": "https://admin.example.com"})
        got = await client.get(URL)

    assert (put.status_code, put.json()) == (200, {"app_url": "https://admin.example.com"})
    assert got.json() == {"app_url": "https://admin.example.com"}
    assert await saved_app_url() == "https://admin.example.com"
    [changed] = await events("notification.app_address_changed")
    assert (changed.actor_id, changed.result) == (str(owner.id), "success")
    assert (changed.target_type, changed.target_id, changed.target_name) == (
        "notification_settings",
        "1",
        "App address",
    )
    assert changed.change == {"app_url": {"before": None, "after": "https://admin.example.com"}}


async def test_a_trailing_slash_is_trimmed(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        put = await client.put(URL, json={"app_url": "http://10.0.0.5:8080/"})

    assert (put.status_code, put.json()) == (200, {"app_url": "http://10.0.0.5:8080"})
    assert await saved_app_url() == "http://10.0.0.5:8080"


@pytest.mark.parametrize(
    "bad",
    [
        "https://admin.example.com/approvals",
        "https://admin.example.com?x=1",
        "https://admin.example.com#top",
        "https://ops:secret@admin.example.com",
        "ftp://admin.example.com",
        "https://",
        "admin.example.com",
        "https://" + "a" * 250 + ".com",
    ],
)
async def test_a_bad_address_is_422_bad_app_address_and_never_echoed(api, clock, bad):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.put(URL, json={"app_url": bad})

    assert (response.status_code, response.json()) == (422, {"detail": "bad_app_address"})
    assert await saved_app_url() is None
    assert await events("notification.app_address_changed") == []


async def test_null_clears_it_and_the_same_value_is_409_no_change(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(URL, json={"app_url": "https://admin.example.com"})
        same = await client.put(URL, json={"app_url": "https://admin.example.com/"})
        cleared = await client.put(URL, json={"app_url": None})
        again = await client.put(URL, json={"app_url": None})

    assert (same.status_code, same.json()) == (409, {"detail": "no_change"})
    assert (cleared.status_code, cleared.json()) == (200, {"app_url": None})
    assert (again.status_code, again.json()) == (409, {"detail": "no_change"})
    assert await saved_app_url() is None
    first, second = await events("notification.app_address_changed")
    assert second.change == {"app_url": {"before": "https://admin.example.com", "after": None}}


async def test_others_get_403(api, clock):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, "ada@example.com") as (ada, admin_client),
        signed_in(api, clock, "aud@example.com", "auditor") as (auditor, auditor_client),
    ):
        await add_grant(ada.id, group.id, "admin")
        answers = []
        for client in (admin_client, auditor_client):
            answers += [await client.get(URL), await client.put(URL, json={"app_url": "https://admin.example.com"})]

    assert [(r.status_code, r.json()) for r in answers] == [(403, {"detail": "forbidden"})] * 4
    routes = ["GET /api/notifications/app-address", "PUT /api/notifications/app-address"]
    denied = await events("access.denied")
    assert [(e.actor_id, e.result_detail) for e in denied] == [
        (str(person.id), {"required": "owner", "route": route}) for person in (ada, auditor) for route in routes
    ]
    assert await saved_app_url() is None
    assert await events("notification.app_address_changed") == []
