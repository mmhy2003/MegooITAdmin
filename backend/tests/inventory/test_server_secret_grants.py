"""A server that moves to another group loses its group's secrets, and a deleted server every secret: one
secret.grants_changed per secret, recorded before the server's own event."""

import pytest
from auth_helpers import make_group, make_server, signed_in
from conftest import owner_session
from sqlalchemy import select, text
from vault_helpers import make_secret

from app.audit import AuditEvent
from app.core.db import SessionLocal

OWNER = "owner@example.com"


async def allow(secret_id, server_id) -> None:
    async with owner_session() as session:
        await session.execute(
            text("INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :secret, :server)"),
            {"secret": secret_id, "server": server_id},
        )
        await session.commit()


async def allowed_on(secret_id) -> list[str]:
    async with owner_session() as session:
        rows = await session.execute(
            text(
                "SELECT servers.name FROM secret_grants JOIN servers ON servers.id = secret_grants.server_id"
                " WHERE secret_grants.secret_id = :secret ORDER BY servers.name"
            ),
            {"secret": secret_id},
        )
        return [row.name for row in rows]


async def recorded(*actions: str) -> list[AuditEvent]:
    async with SessionLocal() as session:
        query = select(AuditEvent).where(AuditEvent.action.in_(actions)).order_by(AuditEvent.seq)
        return list((await session.scalars(query)).all())


@pytest.fixture
async def setting(clean_vault):
    staging = await make_group("staging")
    production = await make_group("production")
    web1 = await make_server(staging.id, "web-1")
    web2 = await make_server(staging.id, "web-2", address="10.0.0.2")
    alpha = await make_secret("alpha", staging.id)
    beta = await make_secret("beta", staging.id)
    shared = await make_secret("shared")
    for secret in (alpha, beta, shared):
        await allow(secret, web1.id)
    await allow(shared, web2.id)
    return {"staging": staging, "production": production, "web1": web1, "alpha": alpha, "beta": beta, "shared": shared}


async def test_a_moved_server_loses_its_group_secrets_with_an_event_each(api, clock, setting):
    web1, production = setting["web1"], setting["production"]
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{web1.id}", json={"group_id": str(production.id)})

    assert response.status_code == 200, response.text
    *granted, moved = await recorded("secret.grants_changed", "server.moved")
    assert moved.action == "server.moved"
    assert [event.action for event in granted] == ["secret.grants_changed"] * 2
    assert [event.target_id for event in granted] == [str(setting["alpha"]), str(setting["beta"])]
    for event, name in zip(granted, ("alpha", "beta"), strict=True):
        assert (event.target_type, event.target_name) == ("secret", name)
        assert event.context == {"server_group_id": str(setting["staging"].id)}
        assert event.change == {"servers": {"before": ["web-1"], "after": []}}
        assert event.result_detail == {"added": [], "removed": [str(web1.id)], "reason": "server_moved"}
    assert await allowed_on(setting["shared"]) == ["web-1", "web-2"]
    assert await allowed_on(setting["alpha"]) == []
    assert await allowed_on(setting["beta"]) == []


async def test_a_deleted_server_loses_every_secret_with_an_event_each(api, clock, setting):
    web1 = setting["web1"]
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.delete(f"/api/servers/{web1.id}")

    assert response.status_code == 204, response.text
    *granted, deleted = await recorded("secret.grants_changed", "server.deleted")
    assert deleted.action == "server.deleted"
    assert [event.target_name for event in granted] == ["alpha", "beta", "shared"]
    assert all(event.result_detail["reason"] == "server_deleted" for event in granted)
    assert all(event.result_detail["removed"] == [str(web1.id)] for event in granted)
    shared = granted[2]
    assert shared.context == {}
    assert shared.change == {"servers": {"before": ["web-1", "web-2"], "after": ["web-2"]}}
    assert await allowed_on(setting["shared"]) == ["web-2"]


async def test_an_edit_without_a_move_records_no_secret_event(api, clock, setting):
    web1 = setting["web1"]
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{web1.id}", json={"address": "10.0.0.9"})

    assert response.status_code == 200, response.text
    assert await recorded("secret.grants_changed") == []
    assert await allowed_on(setting["alpha"]) == ["web-1"]
