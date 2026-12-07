"""The secret-API suite (PRD §10.1, §10.2, §15.1): a value sent to /api/secrets goes in once and never comes back.
A canary sent through every secrets route and refusal is in no answer, event, table or log record; no response model
of the secrets routes has a value field; and a secret created through the API is injected by the executor, with its
use in the usage log. The API's role cannot change a secret's name, type or group."""

import logging
import os

import pytest
from auth_helpers import make_group, make_server
from conftest import owner_session
from executor_helpers import bearer, server
from httpx import Response
from secrets_helpers import person
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from test_secret_leak import MARKER, assert_no_form
from vault_door_helpers import forget_master_key
from vault_helpers import make_secret, register_test_key

from app.core.db import SessionLocal
from app.main import create_app


def canary() -> bytes:
    return b"mita43-canary-" + os.urandom(8).hex().encode()


def assert_no_form_in_answer(value: bytes, response: Response, what: str) -> None:
    assert_no_form(value, response.text, f"the body of {what}")
    for name, header in response.headers.items():
        assert_no_form(value, header, f"the {name} header of {what}")


async def test_a_canary_goes_nowhere_through_every_route_and_refusal(api, clock, clean_vault, caplog):
    caplog.set_level(logging.DEBUG)
    value = canary()
    sent = value.decode()
    staging = await make_group("staging")
    web = await make_server(staging.id, "web-01")
    body = {"name": "deploy-token", "group_id": str(staging.id), "type": "api_token", "value": sent}
    answers: list[tuple[str, int, Response]] = []

    async def call(client, what: str, status: int, method: str, url: str, json: dict | None = None) -> Response:
        response = await client.request(method, url, json=json)
        answers.append((what, status, response))
        return response

    await forget_master_key()
    async with person(api, clock, "owner@example.com", "owner") as (_, owner):
        await call(owner, "a create with no key", 503, "POST", "/api/secrets", body)
        await register_test_key()
        created = await call(owner, "a create", 201, "POST", "/api/secrets", body)
        secret = f"/api/secrets/{created.json()['id']}"
        await call(owner, "a create with a taken name", 409, "POST", "/api/secrets", body | {"name": "DEPLOY-TOKEN"})
        await call(owner, "a rotation", 200, "PUT", f"{secret}/value", {"value": sent, "rotate_by": None})
        for what, refused in (
            ("too short", sent[:5]),
            ("too long", sent * 5000),
            ("with a NUL", sent + "\x00"),
        ):
            refusal = {"value": refused, "rotate_by": None}
            await call(owner, f"a rotation {what}", 422, "PUT", f"{secret}/value", refusal)
        await call(owner, "a wrong body", 422, "PUT", f"{secret}/value", {"value": sent, "rotate_by": "x"})
        await call(
            owner,
            "a reserved env_var",
            422,
            "POST",
            "/api/secrets",
            body | {"name": "other-token", "env_var": "LD_PRELOAD"},
        )
        await call(owner, "a change", 200, "PATCH", secret, {"description": "The deploy token"})
        await call(owner, "the servers", 200, "PUT", f"{secret}/servers", {"server_ids": [str(web.id)]})
        await call(owner, "the usage log", 200, "GET", f"{secret}/usage")
        await call(owner, "the list", 200, "GET", "/api/secrets")

    for what, status, response in answers:
        assert response.status_code == status, (what, response.status_code)
        assert_no_form_in_answer(value, response, what)

    async with owner_session() as session:
        events = list((await session.execute(text("SELECT a::text FROM audit_log a"))).scalars())
        assert events, "no event to search"
        for row in events:
            assert_no_form(value, row, "audit_log")

        # Every column of every table: a row as text holds each of its columns, bytea as hex.
        tables = (
            await session.execute(
                text(
                    "SELECT DISTINCT table_name FROM information_schema.columns"
                    " WHERE table_schema = 'public' AND table_name NOT LIKE '\\_timescaledb%' ORDER BY table_name"
                )
            )
        ).scalars()
        counted: dict[str, int] = {}
        for table in list(tables):
            rows = list((await session.execute(text(f'SELECT t::text FROM "{table}" t'))).scalars())
            counted[table] = len(rows)
            for row in rows:
                assert_no_form(value, row, table)
    assert counted["secrets"] == 1
    assert counted["secret_values"] == 1

    # The secrets routes log nothing today; a record any of them logs later is searched too.
    for record in caplog.records:
        assert_no_form(value, record.getMessage(), record.name)
        assert_no_form(value, repr(record.args), record.name)


def _resolve(schema: dict, components: dict, seen: set[str]) -> list[str]:
    """Every property name in the schema, following $ref, items, anyOf, oneOf and allOf."""
    if ref := schema.get("$ref"):
        name = ref.rsplit("/", 1)[-1]
        if name in seen:
            return []
        seen.add(name)
        return _resolve(components[name], components, seen)
    names: list[str] = []
    for key, inner in schema.get("properties", {}).items():
        names.append(key)
        names += _resolve(inner, components, seen)
    for key in ("items", "additionalProperties"):
        if isinstance(schema.get(key), dict):
            names += _resolve(schema[key], components, seen)
    for key in ("anyOf", "oneOf", "allOf"):
        for inner in schema.get(key, []):
            names += _resolve(inner, components, seen)
    return names


def test_no_secrets_response_model_has_a_value_field():
    spec = create_app().openapi()
    components = spec["components"]["schemas"]
    paths = {path: item for path, item in spec["paths"].items() if path.startswith("/api/secrets")}
    assert len(paths) == 5, sorted(paths)

    names: list[str] = []
    for item in paths.values():
        for operation in item.values():
            for response in operation["responses"].values():
                for content in response.get("content", {}).values():
                    names += _resolve(content["schema"], components, set())

    assert "value_set_at" in names
    assert [name for name in names if name.endswith("value") or name == "value"] == []


async def test_a_secret_created_through_the_api_is_injected_and_its_use_logged(api, clock, executor_door, fake_server):
    target = await server(fake_server, "api-01")
    value = canary()
    body = {
        "name": "TEST_SECRET",
        "group_id": str(target.server_group_id),
        "type": "password",
        "env_var": "TEST_SECRET",
        "value": value.decode(),
        "server_ids": [str(target.id)],
    }

    async with person(api, clock, "owner@example.com", "owner") as (_, owner):
        created = await owner.post("/api/secrets", json=body)
        assert created.status_code == 201, created.text
        ran = await executor_door.post(
            "/internal/executions",
            json={"server_id": str(target.id), "command": 'printf %s "$TEST_SECRET"', "secrets": ["TEST_SECRET"]},
            headers=bearer(),
            timeout=60,
        )
        usage = await owner.get(f"/api/secrets/{created.json()['id']}/usage")

    assert ran.status_code == 200, ran.text
    assert MARKER in ran.json()["output"]
    assert_no_form(value, ran.text, "the executor's answer")
    assert usage.status_code == 200, usage.text
    assert [use["server_name"] for use in usage.json()["items"]] == ["api-01"]


@pytest.mark.parametrize(
    "assignment",
    ["name = 'RENAMED'", "type = 'ssh_key'", "server_group_id = :group"],
    ids=["name", "type", "group"],
)
async def test_the_api_role_cannot_change_a_secrets_name_type_or_group(clean_vault, assignment: str):
    group = (await make_group("staging")).id
    secret = await make_secret("deploy-token", (await make_group("production")).id)

    async with SessionLocal() as session:
        with pytest.raises(ProgrammingError, match="permission denied"):
            await session.execute(
                text(f"UPDATE secrets SET {assignment} WHERE id = :secret"), {"group": group, "secret": secret}
            )
