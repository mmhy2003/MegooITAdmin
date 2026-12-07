"""/api/secrets/{id}/servers sets the servers a secret is allowed on as one whole, and /api/secrets/{id}/usage reads
its usage log in pages of 50, newest first."""

from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import add_grant, events, make_group, make_server
from conftest import owner_session
from secrets_helpers import person
from sqlalchemy import text
from vault_helpers import make_secret, register_test_key


@pytest.fixture
async def secrets_api(api, clock, clean_vault):
    await register_test_key()
    return api


async def owner_execute(sql: str, **params) -> None:
    async with owner_session() as session:
        await session.execute(text(sql), params)
        await session.commit()


async def owner_rows(sql: str, **params) -> list:
    async with owner_session() as session:
        return list((await session.execute(text(sql), params)).all())


async def allow(secret_id, server_id) -> None:
    await owner_execute(
        "INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :secret, :server)",
        secret=secret_id,
        server=server_id,
    )


async def use(secret_id, server_id, server_name: str, used_at: datetime) -> None:
    await owner_execute(
        "INSERT INTO secret_usage (id, secret_id, server_id, server_name, used_at)"
        " VALUES (gen_random_uuid(), :secret, :server, :name, :used_at)",
        secret=secret_id,
        server=server_id,
        name=server_name,
        used_at=used_at,
    )


async def test_a_put_replaces_the_servers_with_one_event(secrets_api, clock):
    staging = await make_group("staging")
    web1 = await make_server(staging.id, "web-01")
    web2 = await make_server(staging.id, "web-02", address="10.0.0.2")
    web3 = await make_server(staging.id, "web-03", address="10.0.0.3")
    secret_id = await make_secret("staging-db", staging.id)
    await allow(secret_id, web1.id)
    await allow(secret_id, web2.id)
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.put(
            f"/api/secrets/{secret_id}/servers", json={"server_ids": [str(web3.id), str(web2.id), str(web3.id)]}
        )

    assert response.status_code == 200, response.text
    assert sorted(response.json()["server_ids"]) == sorted([str(web2.id), str(web3.id)])
    rows = await owner_rows("SELECT server_id FROM secret_grants WHERE secret_id = :id", id=secret_id)
    assert sorted(str(row.server_id) for row in rows) == sorted([str(web2.id), str(web3.id)])
    (event,) = await events("secret.grants_changed")
    assert (event.target_type, event.target_id, event.target_name) == ("secret", str(secret_id), "staging-db")
    assert event.context == {"server_group_id": str(staging.id)}
    assert event.change == {"servers": {"before": ["web-01", "web-02"], "after": ["web-02", "web-03"]}}
    assert event.result_detail == {"added": [str(web3.id)], "removed": [str(web1.id)]}


async def test_a_tool_row_survives_the_put(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    await owner_execute(
        "INSERT INTO secret_grants (id, secret_id, tool) VALUES (gen_random_uuid(), :secret, 'backup')",
        secret=secret_id,
    )
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.put(f"/api/secrets/{secret_id}/servers", json={"server_ids": [str(web.id)]})
        cleared = await owner.put(f"/api/secrets/{secret_id}/servers", json={"server_ids": []})

    assert (response.status_code, response.json()["server_ids"]) == (200, [str(web.id)])
    assert (cleared.status_code, cleared.json()["server_ids"]) == (200, [])
    rows = await owner_rows("SELECT server_id, tool FROM secret_grants WHERE secret_id = :id", id=secret_id)
    assert [(row.server_id, row.tool) for row in rows] == [(None, "backup")]
    first, second = await events("secret.grants_changed")
    assert first.change == {"servers": {"before": [], "after": ["web-01"]}}
    assert second.result_detail == {"added": [], "removed": [str(web.id)]}


async def test_the_same_set_answers_409(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    await allow(secret_id, web.id)
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.put(f"/api/secrets/{secret_id}/servers", json={"server_ids": [str(web.id)]})
    assert (response.status_code, response.json()) == (409, {"detail": "no_change"})
    assert await events("secret.grants_changed") == []


async def test_a_server_of_another_group_answers_server_not_in_group(secrets_api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    web = await make_server(production.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.put(f"/api/secrets/{secret_id}/servers", json={"server_ids": [str(web.id)]})
    assert (response.status_code, response.json()) == (422, {"detail": "server_not_in_group"})
    assert await owner_rows("SELECT id FROM secret_grants") == []


async def test_a_platform_secret_takes_servers_of_any_group(secrets_api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    web = await make_server(staging.id, "web-01")
    db = await make_server(production.id, "db-01", address="10.0.0.2")
    secret_id = await make_secret("smtp-relay")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.put(
            f"/api/secrets/{secret_id}/servers", json={"server_ids": [str(web.id), str(db.id)]}
        )
    assert response.status_code == 200, response.text
    assert sorted(response.json()["server_ids"]) == sorted([str(web.id), str(db.id)])
    (event,) = await events("secret.grants_changed")
    assert event.context == {}
    assert event.change == {"servers": {"before": [], "after": ["db-01", "web-01"]}}


async def test_an_unknown_server_answers_unknown_server(secrets_api, clock):
    secret_id = await make_secret("smtp-relay")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.put(
            f"/api/secrets/{secret_id}/servers", json={"server_ids": ["00000000-0000-4000-8000-000000000001"]}
        )
    assert (response.status_code, response.json()) == (422, {"detail": "unknown_server"})


async def test_the_usage_log_reads_in_pages_newest_first(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    start = datetime(2026, 11, 1, tzinfo=UTC)
    for minute in range(51):
        await use(secret_id, web.id, "web-01", start + timedelta(minutes=minute))
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        first = await owner.get(f"/api/secrets/{secret_id}/usage")
        second = await owner.get(f"/api/secrets/{secret_id}/usage", params={"page": 2})

    assert first.status_code == 200, first.text
    items = first.json()["items"]
    assert (len(items), first.json()["has_more"]) == (50, True)
    assert items[0]["used_at"] == "2026-11-01T00:50:00Z"
    assert items[-1]["used_at"] == "2026-11-01T00:01:00Z"
    assert set(items[0]) == {"id", "used_at", "server_id", "server_name", "tool"}
    assert (items[0]["server_id"], items[0]["server_name"], items[0]["tool"]) == (str(web.id), "web-01", None)
    assert second.status_code == 200
    assert [item["used_at"] for item in second.json()["items"]] == ["2026-11-01T00:00:00Z"]
    assert second.json()["has_more"] is False


async def test_a_use_on_a_deleted_server_keeps_the_server_name(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    await use(secret_id, web.id, "web-01", datetime(2026, 11, 1, tzinfo=UTC))
    await owner_execute("DELETE FROM servers WHERE id = :id", id=web.id)
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.get(f"/api/secrets/{secret_id}/usage")
    ((item,), has_more) = response.json()["items"], response.json()["has_more"]
    assert (item["server_id"], item["server_name"], has_more) == (None, "web-01", False)


async def test_page_zero_answers_422(secrets_api, clock):
    secret_id = await make_secret("smtp-relay")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.get(f"/api/secrets/{secret_id}/usage", params={"page": 0})
    assert response.status_code == 422


async def test_an_auditor_and_an_admin_without_the_switch_get_403(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    async with person(secrets_api, clock, "auditor@example.com", "auditor") as (_, auditor):
        audited = await auditor.get(f"/api/secrets/{secret_id}/usage")
    async with person(secrets_api, clock, "admin@example.com") as (user, admin):
        await add_grant(user.id, staging.id, "admin", manage_secrets=False)
        usage = await admin.get(f"/api/secrets/{secret_id}/usage")
        servers = await admin.put(f"/api/secrets/{secret_id}/servers", json={"server_ids": [str(web.id)]})
    for response in (audited, usage, servers):
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert await events("secret.grants_changed") == []
