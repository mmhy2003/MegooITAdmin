"""The vault's storage rules, as the database enforces them on the API role (PRD §10.1, §10.2)."""

from uuid import UUID

import pytest
from conftest import owner_session
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from vault_helpers import make_group, make_secret, make_server

from app.core.db import SessionLocal

pytestmark = pytest.mark.usefixtures("clean_auth")


async def grant(secret_id: UUID, server_id: UUID | None = None, tool: str | None = None) -> None:
    """Allows the secret on a server or for a tool, as the API role."""
    async with SessionLocal() as session:
        await session.execute(
            text(
                "INSERT INTO secret_grants (id, secret_id, server_id, tool)"
                " VALUES (gen_random_uuid(), :secret, :server, :tool)"
            ),
            {"secret": secret_id, "server": server_id, "tool": tool},
        )
        await session.commit()


async def granted_secrets(server_id: UUID) -> set[UUID]:
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT secret_id FROM secret_grants WHERE server_id = :server"), {"server": server_id}
        )
        return set(rows.scalars())


async def test_a_group_secret_is_refused_on_another_groups_server():
    web = await make_group("Web")
    db = await make_group("Databases")
    db_01 = await make_server(db, "db-01")
    secret = await make_secret("WEB_DEPLOY_KEY", web, type="ssh_key")

    with pytest.raises(IntegrityError) as exc:
        await grant(secret, server_id=db_01)

    assert "secret_grants_server_group_check" in str(exc.value.orig)
    assert await granted_secrets(db_01) == set()


async def test_a_group_secret_is_accepted_on_its_groups_server():
    db = await make_group("Databases")
    db_01 = await make_server(db, "db-01")
    secret = await make_secret("DB_BACKUP_PASSWORD", db)

    await grant(secret, server_id=db_01)

    assert await granted_secrets(db_01) == {secret}


async def test_a_platform_secret_is_accepted_on_any_server():
    web_01 = await make_server(await make_group("Web"), "web-01")
    db_01 = await make_server(await make_group("Databases"), "db-01")
    secret = await make_secret("MONITORING_TOKEN", type="api_token")

    await grant(secret, server_id=web_01)
    await grant(secret, server_id=db_01)

    assert await granted_secrets(web_01) == {secret}
    assert await granted_secrets(db_01) == {secret}


async def test_a_moved_server_loses_its_group_secrets_grants_and_keeps_the_platform_ones():
    db = await make_group("Databases")
    web = await make_group("Web")
    db_01 = await make_server(db, "db-01")
    group_secret = await make_secret("DB_BACKUP_PASSWORD", db)
    platform_secret = await make_secret("MONITORING_TOKEN", type="api_token")
    await grant(group_secret, server_id=db_01)
    await grant(platform_secret, server_id=db_01)

    async with SessionLocal() as session:
        await session.execute(
            text("UPDATE servers SET server_group_id = :other WHERE id = :server"), {"other": web, "server": db_01}
        )
        await session.commit()

    assert await granted_secrets(db_01) == {platform_secret}


@pytest.mark.parametrize("both", [True, False], ids=["both", "neither"])
async def test_a_grant_names_exactly_one_server_or_tool(both: bool):
    db_01 = await make_server(await make_group("Databases"), "db-01")
    secret = await make_secret("MONITORING_TOKEN", type="api_token")

    with pytest.raises(IntegrityError) as exc:
        if both:
            await grant(secret, server_id=db_01, tool="run_command")
        else:
            await grant(secret)

    assert "secret_grants_target_check" in str(exc.value.orig)


async def test_a_secret_name_is_unique_without_regard_to_case():
    await make_secret("db_pass")

    with pytest.raises(IntegrityError) as exc:
        await make_secret("Db_Pass")

    assert "secrets_name_key" in str(exc.value.orig)
