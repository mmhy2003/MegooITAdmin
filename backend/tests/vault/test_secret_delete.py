"""DELETE /api/secrets/{id} deletes a secret with its value, its allowed servers and its usage log; its event keeps
every field, the servers and how often and when it was last used, never the value."""

from datetime import UTC, datetime

import pytest
from auth_helpers import add_grant, events, make_group, make_server
from conftest import owner_session
from secrets_helpers import person
from sqlalchemy import text
from vault_helpers import make_secret, register_test_key

VALUE = "correct horse battery staple"


@pytest.fixture
async def secrets_api(api, clock, clean_vault):
    await register_test_key()
    return api


async def owner_execute(sql: str, **params) -> None:
    async with owner_session() as session:
        await session.execute(text(sql), params)
        await session.commit()


async def owner_count(table: str, secret_id) -> int:
    """The rows of the table that belong to the secret, read as the owner."""
    column = "id" if table == "secrets" else "secret_id"
    async with owner_session() as session:
        return await session.scalar(text(f"SELECT count(*) FROM {table} WHERE {column} = :id"), {"id": secret_id})


async def use(secret_id, server_id, used_at: datetime) -> None:
    await owner_execute(
        "INSERT INTO secret_usage (id, secret_id, server_id, server_name, used_at)"
        " VALUES (gen_random_uuid(), :secret, :server, 'web-01', :used_at)",
        secret=secret_id,
        server=server_id,
        used_at=used_at,
    )


async def test_a_delete_takes_the_value_the_servers_and_the_usage_log(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    db = await make_server(staging.id, "db-01", address="10.0.0.2")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        created = await owner.post(
            "/api/secrets",
            json={
                "name": "staging-db",
                "group_id": str(staging.id),
                "type": "password",
                "value": VALUE,
                "description": "The staging database",
                "env_var": "DB_PASSWORD",
                "rotate_by": "2027-03-01",
                "server_ids": [str(web.id), str(db.id)],
            },
        )
        assert created.status_code == 201, created.text
        secret_id = created.json()["id"]
        await use(secret_id, web.id, datetime(2026, 11, 1, 8, tzinfo=UTC))
        await use(secret_id, web.id, datetime(2026, 11, 2, 9, 30, tzinfo=UTC))
        response = await owner.delete(f"/api/secrets/{secret_id}")
        again = await owner.delete(f"/api/secrets/{secret_id}")

    assert response.status_code == 204, response.text
    assert response.content == b""
    for table in ("secrets", "secret_values", "secret_grants", "secret_usage"):
        assert await owner_count(table, secret_id) == 0, table
    (event,) = await events("secret.deleted")
    assert (event.target_type, event.target_id, event.target_name) == ("secret", secret_id, "staging-db")
    assert event.context == {"server_group_id": str(staging.id)}
    assert event.change == {
        "name": {"before": "staging-db", "after": None},
        "group": {"before": "staging", "after": None},
        "type": {"before": "password", "after": None},
        "description": {"before": "The staging database", "after": None},
        "env_var": {"before": "DB_PASSWORD", "after": None},
        "rotate_by": {"before": "2027-03-01", "after": None},
        "servers": {"before": ["db-01", "web-01"], "after": None},
    }
    assert event.result_detail == {"uses": 2, "last_used_at": "2026-11-02T09:30:00+00:00"}
    assert VALUE not in str(event.change) + str(event.result_detail)
    assert (again.status_code, again.json()) == (404, {"detail": "not_found"})
    assert len(await events("secret.deleted")) == 1


async def test_a_secret_never_used_records_no_last_use(secrets_api, clock):
    secret_id = await make_secret("smtp-relay")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.delete(f"/api/secrets/{secret_id}")
    assert response.status_code == 204, response.text
    (event,) = await events("secret.deleted")
    assert event.context == {}
    assert event.result_detail == {"uses": 0, "last_used_at": None}


async def test_an_admin_of_another_group_and_a_non_owner_on_a_platform_secret_get_404(secrets_api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    group_secret = await make_secret("staging-db", staging.id)
    platform_secret = await make_secret("smtp-relay")
    async with person(secrets_api, clock, "other@example.com") as (user, other):
        await add_grant(user.id, production.id, "admin")
        theirs = await other.delete(f"/api/secrets/{group_secret}")
        platform = await other.delete(f"/api/secrets/{platform_secret}")
    for response in (theirs, platform):
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await owner_count("secrets", group_secret) == 1
    assert await owner_count("secrets", platform_secret) == 1
    assert await events("secret.deleted") == []
