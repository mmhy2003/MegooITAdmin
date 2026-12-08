"""require_secret_manager: a group's secrets are for those who hold Manage secrets in it, platform secrets for
Owners. A secret the person does not see answers 404, one they see but may not manage 403."""

import uuid
from typing import Annotated

import pytest
from auth_helpers import add_grant, events, make_group, set_switch
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from secrets_helpers import person
from vault_helpers import make_secret

from app.access.deps import require_secret_manager
from app.main import create_app
from app.vault.deps import scope_of_new_secret, scope_of_secret, secret_in
from app.vault.schemas import SecretIn

CLIENT = ("127.0.0.1", 50000)
VALUE = "correct horse battery staple"


@pytest.fixture
async def probe_api(clean_vault, clock, vault_door):
    """The real app with two probe routes behind the secrets guard, and the vault door in-process."""
    app = create_app()

    @app.get("/api/probe/secrets/{secret_id}", dependencies=[Depends(require_secret_manager(scope=scope_of_secret))])
    async def probe_secret(secret_id: uuid.UUID) -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/probe/secrets", dependencies=[Depends(require_secret_manager(scope=scope_of_new_secret))])
    async def probe_new_secret(body: Annotated[SecretIn, Depends(secret_in)]) -> dict[str, str]:
        return {"name": body.name}

    transport = ASGITransport(app=app, client=CLIENT)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def new_secret(group_id: uuid.UUID | None = None) -> dict:
    return {
        "name": "deploy-token",
        "group_id": None if group_id is None else str(group_id),
        "type": "api_token",
        "value": VALUE,
    }


async def test_an_owner_manages_group_and_platform_secrets_existing_and_new(probe_api, clock):
    staging = await make_group("staging")
    group_secret = await make_secret("staging-db", staging.id)
    platform_secret = await make_secret("smtp-relay")
    async with person(probe_api, clock, "owner@example.com", "owner") as (_, owner):
        for secret_id in (group_secret, platform_secret):
            response = await owner.get(f"/api/probe/secrets/{secret_id}")
            assert (response.status_code, response.json()) == (200, {"ok": True})
        for group_id in (staging.id, None):
            response = await owner.post("/api/probe/secrets", json=new_secret(group_id))
            assert (response.status_code, response.json()) == (200, {"name": "deploy-token"})
    assert await events("access.denied") == []


async def test_an_admin_of_staging_manages_staging_secrets_only(probe_api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    staging_secret = await make_secret("staging-db", staging.id)
    production_secret = await make_secret("production-db", production.id)
    platform_secret = await make_secret("smtp-relay")
    async with person(probe_api, clock, "admin@example.com") as (user, admin):
        grant = await add_grant(user.id, staging.id, "admin")
        assert (await admin.get(f"/api/probe/secrets/{staging_secret}")).status_code == 200
        assert (await admin.post("/api/probe/secrets", json=new_secret(staging.id))).status_code == 200

        # Production is not seen: its secret cannot be told from one that does not exist.
        response = await admin.get(f"/api/probe/secrets/{production_secret}")
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
        response = await admin.post("/api/probe/secrets", json=new_secret(production.id))
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})

        # A platform secret is for Owners: an existing one is not seen, a new one is refused.
        response = await admin.get(f"/api/probe/secrets/{platform_secret}")
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
        response = await admin.post("/api/probe/secrets", json=new_secret())
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})

        await set_switch(grant.id, "manage_secrets", False)
        response = await admin.get(f"/api/probe/secrets/{staging_secret}")
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
        response = await admin.post("/api/probe/secrets", json=new_secret(staging.id))
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})


async def test_an_operator_of_staging_gets_403(probe_api, clock):
    staging = await make_group("staging")
    staging_secret = await make_secret("staging-db", staging.id)
    async with person(probe_api, clock, "operator@example.com") as (user, operator):
        await add_grant(user.id, staging.id, "operator")
        response = await operator.get(f"/api/probe/secrets/{staging_secret}")
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
        response = await operator.post("/api/probe/secrets", json=new_secret(staging.id))
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})


async def test_an_auditor_gets_403_for_a_group_secret_and_404_for_a_platform_secret(probe_api, clock):
    production = await make_group("production")
    group_secret = await make_secret("production-db", production.id)
    platform_secret = await make_secret("smtp-relay")
    async with person(probe_api, clock, "auditor@example.com", "auditor") as (_, auditor):
        response = await auditor.get(f"/api/probe/secrets/{group_secret}")
        assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
        response = await auditor.get(f"/api/probe/secrets/{platform_secret}")
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_a_missing_secret_answers_404_without_an_access_denied_event(probe_api, clock):
    async with person(probe_api, clock, "owner@example.com", "owner") as (_, owner):
        response = await owner.get(f"/api/probe/secrets/{uuid.uuid4()}")
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    async with person(probe_api, clock, "admin@example.com") as (_, admin):
        response = await admin.get(f"/api/probe/secrets/{uuid.uuid4()}")
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await events("access.denied") == []


async def test_each_refusal_leaves_one_access_denied_event(probe_api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    production_secret = await make_secret("production-db", production.id)
    platform_secret = await make_secret("smtp-relay")
    async with person(probe_api, clock, "admin@example.com") as (user, admin):
        await add_grant(user.id, staging.id, "admin", manage_secrets=False)
        staging_secret = await make_secret("staging-db", staging.id)

        one = "GET /api/probe/secrets/{secret_id}"
        new = "POST /api/probe/secrets"
        refusals = [
            (lambda: admin.get(f"/api/probe/secrets/{production_secret}"), 404, production.id, one),
            (lambda: admin.get(f"/api/probe/secrets/{staging_secret}"), 403, staging.id, one),
            (lambda: admin.post("/api/probe/secrets", json=new_secret(staging.id)), 403, staging.id, new),
            (lambda: admin.get(f"/api/probe/secrets/{platform_secret}"), 404, None, one),
            (lambda: admin.post("/api/probe/secrets", json=new_secret()), 403, None, new),
        ]
        for count, (call, status, group_id, route) in enumerate(refusals, start=1):
            assert (await call()).status_code == status
            recorded = await events("access.denied")
            assert len(recorded) == count
            event = recorded[-1]
            assert (event.actor_type, event.actor_id, event.actor_name) == ("human", str(user.id), "admin")
            assert event.result == "failure"
            assert event.result_detail == {"required": "manage_secrets", "route": route}
            if group_id is None:
                assert (event.target_type, event.target_id) == (None, None)
            else:
                assert (event.target_type, event.target_id) == ("server_group", str(group_id))
