from datetime import UTC, datetime
from uuid import uuid4

import asyncssh
import pytest
from alerts_helpers import alerts_of, make_rule
from auth_helpers import actions, add_grant, events, make_group, make_server, signed_in
from conftest import owner_session
from kb_helpers import monitored
from sqlalchemy import func, select, update

from app.alerts.models import Alert, AlertRule
from app.inventory.models import Server, ServerStatus, ServerTag
from app.kb import facts
from app.kb.models import KbEntry, KbFacts
from app.ssh import hostkeys

OWNER = "owner@example.com"
ADMIN = "ada@example.com"
OPERATOR = "otto@example.com"


async def rows_of(server_id) -> tuple[int, int]:
    """The servers and server_tags rows left for the server, read as the owner of the tables."""
    async with owner_session() as session:
        servers = await session.scalar(select(func.count()).select_from(Server).where(Server.id == server_id))
        tags = await session.scalar(select(func.count()).select_from(ServerTag).where(ServerTag.server_id == server_id))
        return servers, tags


async def test_an_admin_removes_a_server_and_its_tags(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01", port=2222, role="db", tags=("web", "eu-west"))
    async with signed_in(api, clock, ADMIN) as (ada, client):
        await add_grant(ada.id, staging.id, "admin")
        response = await client.delete(f"/api/servers/{server.id}")

    assert response.status_code == 204, response.text
    assert response.content == b""
    assert await rows_of(server.id) == (0, 0)

    (deleted,) = await events("server.deleted")
    assert (deleted.actor_id, deleted.result, deleted.mfa) == (str(ada.id), "success", True)
    assert (deleted.target_type, deleted.target_id, deleted.target_name) == ("server", str(server.id), "db-01")
    assert deleted.context == {"server_group_id": str(staging.id)}
    assert deleted.change == {
        "address": {"before": "10.0.0.1", "after": None},
        "connection_settings": {
            "before": {"username": "megoo", "terminal_accounts": [], "vnc_port": None, "command_account": None},
            "after": None,
        },
        "group": {"before": "staging", "after": None},
        "metrics_interval_seconds": {"before": 5, "after": None},
        "name": {"before": "db-01", "after": None},
        "os": {"before": "linux", "after": None},
        "port": {"before": 2222, "after": None},
        "role": {"before": "db", "after": None},
        "tags": {"before": ["eu-west", "web"], "after": None},
    }


@pytest.mark.usefixtures("clean_alerts")
@pytest.mark.parametrize("email, platform_role", [(OWNER, "owner"), (ADMIN, None)])
async def test_removing_a_server_deletes_its_rules_with_their_events(api, clock, email, platform_role):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    other = await make_server(staging.id, "db-02")
    rule = await make_rule(name="db-01 disk", server_id=server.id, threshold=95)
    kept = (await make_rule(name="Everywhere"), await make_rule(name="db-02 disk", server_id=other.id))
    async with owner_session() as session:
        session.add(
            Alert(
                server_id=server.id,
                rule_id=kept[0].id,
                rule_name=kept[0].name,
                metric=kept[0].metric,
                comparison=kept[0].comparison,
                threshold=kept[0].threshold,
                duration_seconds=kept[0].duration_seconds,
                severity=kept[0].severity,
                instance="/",
                state="firing",
                fired_at=datetime(2026, 11, 23, 11, 0, tzinfo=UTC),
            )
        )
        await session.commit()
    async with signed_in(api, clock, email, platform_role) as (user, client):
        if platform_role is None:
            await add_grant(user.id, staging.id, "admin")
        response = await client.delete(f"/api/servers/{server.id}")

    assert response.status_code == 204, response.text
    async with owner_session() as session:
        left = set((await session.scalars(select(AlertRule.id))).all())
    assert left == {r.id for r in kept}
    assert await alerts_of(server.id) == []
    assert [a for a in await actions() if a in ("alert_rule.deleted", "server.deleted")] == [
        "alert_rule.deleted",
        "server.deleted",
    ]
    (deleted,) = await events("alert_rule.deleted")
    assert (deleted.actor_id, deleted.result, deleted.mfa) == (str(user.id), "success", True)
    assert (deleted.target_type, deleted.target_id, deleted.target_name) == ("alert_rule", str(rule.id), "db-01 disk")
    assert deleted.change == {
        "name": {"before": "db-01 disk", "after": None},
        "metric": {"before": "disk.used_percent", "after": None},
        "comparison": {"before": "above", "after": None},
        "threshold": {"before": "95", "after": None},
        "duration_seconds": {"before": 0, "after": None},
        "severity": {"before": "critical", "after": None},
        "server_id": {"before": str(server.id), "after": None},
        "enabled": {"before": True, "after": None},
    }


async def test_removing_a_server_removes_its_monitoring_state(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    async with owner_session() as session:
        session.add(ServerStatus(server_id=server.id, state="reachable", last_sample_at=func.now()))
        await session.commit()

    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.delete(f"/api/servers/{server.id}")

    assert response.status_code == 204, response.text
    async with owner_session() as session:
        left = await session.scalar(
            select(func.count()).select_from(ServerStatus).where(ServerStatus.server_id == server.id)
        )
    assert left == 0


async def test_removing_a_server_removes_its_automatic_profile_and_facts(api, clock):
    staging = await make_group("staging")
    server = await monitored(staging.id, "db-01")
    assert await facts.run_pass() == 1

    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.delete(f"/api/servers/{server.id}")

    assert response.status_code == 204, response.text
    async with owner_session() as session:
        for table in (KbEntry, KbFacts):
            assert await session.scalar(select(func.count()).select_from(table)) == 0
    recorded = [action for action in await actions() if action in ("kb_entry.deleted", "server.deleted")]
    assert recorded == ["kb_entry.deleted", "server.deleted"]


async def test_a_server_without_role_or_tags_records_no_role(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.delete(f"/api/servers/{server.id}")

    assert response.status_code == 204, response.text
    (deleted,) = await events("server.deleted")
    assert "role" not in deleted.change
    assert deleted.change["tags"] == {"before": [], "after": None}


async def test_removal_records_the_pinned_fingerprint(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    key = hostkeys.openssh_line(asyncssh.generate_private_key("ssh-ed25519"))
    async with owner_session() as session:
        await session.execute(
            update(Server).where(Server.id == server.id).values(host_key=key, host_key_pinned_at=func.now())
        )
        await session.commit()
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.delete(f"/api/servers/{server.id}")

    assert response.status_code == 204, response.text
    (deleted,) = await events("server.deleted")
    assert deleted.change["host_key_fingerprint"] == {"before": hostkeys.fingerprint(key), "after": None}


async def test_an_operator_cannot_remove_and_a_stranger_does_not_see_it(api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    server = await make_server(staging.id, "db-01", tags=("web",))
    async with (
        signed_in(api, clock, OPERATOR) as (otto, operator),
        signed_in(api, clock, ADMIN) as (ada, stranger),
    ):
        await add_grant(otto.id, staging.id, "operator")
        await add_grant(ada.id, production.id, "admin")
        refused = await operator.delete(f"/api/servers/{server.id}")
        hidden = await stranger.delete(f"/api/servers/{server.id}")

    assert (refused.status_code, refused.json()) == (403, {"detail": "forbidden"})
    assert (hidden.status_code, hidden.json()) == (404, {"detail": "not_found"})
    assert await rows_of(server.id) == (1, 1)
    assert await events("server.deleted") == []


async def test_removing_a_server_that_does_not_exist_answers_404(api, clock):
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.delete(f"/api/servers/{uuid4()}")

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await events("server.deleted") == []
