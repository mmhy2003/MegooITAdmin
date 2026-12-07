"""/api/secrets: an Owner, or a group's Manage secrets holder, lists and creates secrets. A value goes in once and
never comes back, in an answer or an event."""

import uuid
from datetime import UTC, datetime

import pytest
from auth_helpers import add_grant, audit_rows, events, make_group, make_server
from conftest import owner_session
from secrets_helpers import person
from sqlalchemy import text
from vault_helpers import make_secret, register_test_key

from app.vault.schemas import SecretOut

VALUE = "correct horse battery staple"


@pytest.fixture
async def secrets_api(api, clock, clean_vault):
    return api


def new_secret(name: str = "deploy-token", group_id: uuid.UUID | None = None, **fields) -> dict:
    return {
        "name": name,
        "group_id": None if group_id is None else str(group_id),
        "type": "api_token",
        "value": VALUE,
    } | fields


async def owner_rows(sql: str, **params) -> list:
    async with owner_session() as session:
        return list((await session.execute(text(sql), params)).all())


async def test_an_owner_creates_a_platform_secret_and_a_group_secret(secrets_api, clock):
    await register_test_key()
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    db = await make_server(staging.id, "db-01", address="10.0.0.2")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        platform = await owner.post(
            "/api/secrets", json=new_secret("smtp-relay", type="password", rotate_by="2027-03-01")
        )
        group = await owner.post(
            "/api/secrets",
            json=new_secret(
                "staging-db",
                staging.id,
                type="database_credential",
                description="  The staging database  ",
                env_var="DB_PASSWORD",
                server_ids=[str(web.id), str(db.id), str(web.id)],
            ),
        )

    assert platform.status_code == 201, platform.text
    assert group.status_code == 201, group.text
    for response in (platform, group):
        assert set(response.json()) == set(SecretOut.model_fields)
        assert VALUE not in response.text
    body = group.json()
    assert (body["name"], body["group_id"], body["group_name"], body["type"]) == (
        "staging-db",
        str(staging.id),
        "staging",
        "database_credential",
    )
    assert (body["description"], body["env_var"], body["rotate_by"], body["last_used_at"]) == (
        "The staging database",
        "DB_PASSWORD",
        None,
        None,
    )
    assert sorted(body["server_ids"]) == sorted([str(web.id), str(db.id)])
    assert (platform.json()["group_id"], platform.json()["group_name"]) == (None, None)
    assert (platform.json()["rotate_by"], platform.json()["server_ids"]) == ("2027-03-01", [])

    # Each value is sealed in secret_values.
    sealed = await owner_rows("SELECT secret_id FROM secret_values ORDER BY secret_id")
    assert sorted(str(row.secret_id) for row in sealed) == sorted([platform.json()["id"], body["id"]])

    created = await events("secret.created")
    assert len(created) == 2
    platform_event, group_event = created
    assert (platform_event.target_type, platform_event.target_id, platform_event.target_name) == (
        "secret",
        platform.json()["id"],
        "smtp-relay",
    )
    assert platform_event.context == {}
    assert platform_event.change == {
        "name": {"before": None, "after": "smtp-relay"},
        "type": {"before": None, "after": "password"},
        "rotate_by": {"before": None, "after": "2027-03-01"},
        "servers": {"before": None, "after": []},
    }
    assert (group_event.target_type, group_event.target_id, group_event.target_name) == (
        "secret",
        body["id"],
        "staging-db",
    )
    assert group_event.context == {"server_group_id": str(staging.id)}
    assert group_event.change == {
        "name": {"before": None, "after": "staging-db"},
        "group": {"before": None, "after": "staging"},
        "type": {"before": None, "after": "database_credential"},
        "description": {"before": None, "after": "The staging database"},
        "env_var": {"before": None, "after": "DB_PASSWORD"},
        "servers": {"before": None, "after": ["db-01", "web-01"]},
    }
    assert all(VALUE not in row for row in await audit_rows())


async def test_an_empty_description_is_stored_as_none(secrets_api, clock):
    await register_test_key()
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret(description="   "))
    assert (response.status_code, response.json()["description"]) == (201, None)


async def test_an_admin_with_the_switch_creates_in_their_group_and_never_a_platform_secret(secrets_api, clock):
    await register_test_key()
    staging = await make_group("staging")
    async with person(secrets_api, clock, "admin@example.com") as (user, admin):
        await add_grant(user.id, staging.id, "admin")
        created = await admin.post("/api/secrets", json=new_secret("staging-token", staging.id))
        platform = await admin.post("/api/secrets", json=new_secret("smtp-relay"))
    assert (created.status_code, created.json()["group_id"]) == (201, str(staging.id))
    assert (platform.status_code, platform.json()) == (403, {"detail": "forbidden"})
    assert [event.target_name for event in await events("secret.created")] == ["staging-token"]


async def test_a_name_taken_in_another_case_and_another_group_answers_409(secrets_api, clock):
    await register_test_key()
    staging = await make_group("staging")
    production = await make_group("production")
    await make_secret("Deploy-Token", staging.id)
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret("deploy-token", production.id))
    assert (response.status_code, response.json()) == (409, {"detail": "secret_name_taken"})
    assert await events("secret.created") == []


async def test_a_reserved_environment_variable_name_answers_422(secrets_api, clock):
    await register_test_key()
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret(env_var="ld_preload"))
    assert (response.status_code, response.json()) == (422, {"detail": "env_var_reserved"})


async def test_an_unknown_group_answers_422_to_an_owner(secrets_api, clock):
    await register_test_key()
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret(group_id=uuid.uuid4()))
    assert (response.status_code, response.json()) == (422, {"detail": "unknown_group"})


async def test_an_unknown_or_unseen_server_answers_unknown_server(secrets_api, clock):
    await register_test_key()
    staging = await make_group("staging")
    production = await make_group("production")
    hidden = await make_server(production.id, "prod-01")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        missing = await owner.post("/api/secrets", json=new_secret(server_ids=[str(uuid.uuid4())]))
    async with person(secrets_api, clock, "admin@example.com") as (user, admin):
        await add_grant(user.id, staging.id, "admin")
        unseen = await admin.post("/api/secrets", json=new_secret(group_id=staging.id, server_ids=[str(hidden.id)]))
    for response in (missing, unseen):
        assert (response.status_code, response.json()) == (422, {"detail": "unknown_server"})
    assert await owner_rows("SELECT id FROM secrets") == []


async def test_a_server_of_another_group_answers_server_not_in_group(secrets_api, clock):
    await register_test_key()
    staging = await make_group("staging")
    production = await make_group("production")
    prod = await make_server(production.id, "prod-01")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret(group_id=staging.id, server_ids=[str(prod.id)]))
        # A platform secret may be allowed on a server of any group.
        platform = await owner.post("/api/secrets", json=new_secret(server_ids=[str(prod.id)]))
    assert (response.status_code, response.json()) == (422, {"detail": "server_not_in_group"})
    assert (platform.status_code, platform.json()["server_ids"]) == (201, [str(prod.id)])


async def test_without_a_master_key_nothing_is_saved(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret(group_id=staging.id, server_ids=[str(web.id)]))
    assert (response.status_code, response.json()) == (503, {"detail": "vault_not_ready"})
    assert await owner_rows("SELECT id FROM secrets") == []
    assert await owner_rows("SELECT id FROM secret_grants") == []
    assert await events("secret.created") == []


async def test_a_refused_value_is_not_repeated(secrets_api, clock):
    await register_test_key()
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.post("/api/secrets", json=new_secret(value="short-1"))
    assert response.status_code == 422
    assert "short-1" not in response.text


async def test_the_list_holds_what_the_person_manages(secrets_api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    await make_secret("smtp-relay")
    await make_secret("staging-db", staging.id)
    await make_secret("Production-DB", production.id)
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        everything = await owner.get("/api/secrets")
    async with person(secrets_api, clock, "admin@example.com") as (user, admin):
        await add_grant(user.id, staging.id, "admin")
        await add_grant(user.id, production.id, "admin", manage_secrets=False)
        managed = await admin.get("/api/secrets")
    async with person(secrets_api, clock, "operator@example.com") as (user, operator):
        await add_grant(user.id, staging.id, "operator")
        operated = await operator.get("/api/secrets")
    async with person(secrets_api, clock, "auditor@example.com", "auditor") as (_, auditor):
        audited = await auditor.get("/api/secrets")

    assert everything.status_code == 200
    assert [s["name"] for s in everything.json()] == ["Production-DB", "smtp-relay", "staging-db"]
    assert [(s["name"], s["group_name"]) for s in managed.json()] == [("staging-db", "staging")]
    assert (operated.status_code, operated.json()) == (200, [])
    assert (audited.status_code, audited.json()) == (200, [])


async def test_the_list_gives_the_last_use_and_the_servers_without_tools(secrets_api, clock):
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    secret_id = await make_secret("staging-db", staging.id)
    await make_secret("unused-token", staging.id)
    async with owner_session() as session:
        await session.execute(
            text("INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :secret, :server)"),
            {"secret": secret_id, "server": web.id},
        )
        await session.execute(
            text("INSERT INTO secret_grants (id, secret_id, tool) VALUES (gen_random_uuid(), :secret, 'backup')"),
            {"secret": secret_id},
        )
        for used_at in (datetime(2026, 11, 1, 10, tzinfo=UTC), datetime(2026, 11, 3, 8, 30, tzinfo=UTC)):
            await session.execute(
                text(
                    "INSERT INTO secret_usage (id, secret_id, server_id, server_name, used_at)"
                    " VALUES (gen_random_uuid(), :secret, :server, 'web-01', :used_at)"
                ),
                {"secret": secret_id, "server": web.id, "used_at": used_at},
            )
        await session.commit()
    async with person(secrets_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.get("/api/secrets")
    used, unused = response.json()
    assert (used["name"], used["server_ids"], used["last_used_at"]) == (
        "staging-db",
        [str(web.id)],
        "2026-11-03T08:30:00Z",
    )
    assert (unused["name"], unused["server_ids"], unused["last_used_at"]) == ("unused-token", [], None)
