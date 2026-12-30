"""The vault's storage rules, as the database enforces them (PRD §10.1, §10.2): only the executor's role selects the
encrypted columns and opens a value, the API role seals and never opens, and a group secret stays on its group's
servers."""

import base64
import os
from uuid import UUID, uuid4

import pytest
from conftest import owner_session
from security.test_secret_leak import assert_no_form
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from vault_door_helpers import BACKEND_TOKEN, COLLECTOR_TOKEN, GATEWAY_TOKEN, LOGS_TOKEN, vault_app, vault_client
from vault_helpers import make_group, make_secret, make_server, register_test_key

from app.core.db import SessionLocal
from app.core.db_roles import COLLECTOR_ROLE, EXECUTOR_ROLE, LOGS_ROLE
from app.vault.backend import DatabaseSecretBackend
from app.vault.value import SecretValue

pytestmark = pytest.mark.usefixtures("clean_vault")

INSUFFICIENT_PRIVILEGE = "42501"
UNIQUE_VIOLATION = "23505"
VAULT_TABLES = ("vault_keys", "secrets", "secret_values", "secret_grants", "secret_usage")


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


async def put_as_api(secret_id: UUID, value: bytes) -> None:
    async with SessionLocal() as session:
        await DatabaseSecretBackend(session).put(secret_id, SecretValue(value))
        await session.commit()


async def registered_key_id() -> UUID:
    """Registers a test master key and returns its vault_keys ID."""
    await register_test_key()
    async with owner_session() as session:
        return (await session.execute(text("SELECT id FROM vault_keys WHERE retired_at IS NULL"))).scalar_one()


async def assert_denied(session, sql: str, params: dict | None = None) -> None:
    """The statement fails with insufficient_privilege, and the session's transaction is rolled back."""
    with pytest.raises(DBAPIError) as exc:
        await session.execute(text(sql), params or {})
    await session.rollback()
    assert exc.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize("column", ["wrapped_key", "ciphertext"])
async def test_the_api_role_is_denied_the_encrypted_columns(column: str):
    async with SessionLocal() as session:
        await assert_denied(session, f"SELECT {column} FROM secret_values")
        await assert_denied(session, "SELECT * FROM secret_values")


@pytest.mark.parametrize("table", VAULT_TABLES)
@pytest.mark.parametrize("role", [COLLECTOR_ROLE, LOGS_ROLE])
async def test_the_collector_and_logs_roles_are_denied_every_vault_table(role: str, table: str):
    async with owner_session() as session:
        await session.execute(text(f"SET LOCAL ROLE {role}"))
        await assert_denied(session, f"SELECT 1 FROM {table}")


async def test_only_the_executor_role_can_select_the_encrypted_columns():
    # Built-in pg_* roles are left out; a role made a member of pg_read_all_data would still show up here.
    async with owner_session() as session:
        roles = (
            await session.execute(
                text(
                    r"SELECT rolname FROM pg_roles r WHERE NOT r.rolsuper AND r.rolname NOT LIKE 'pg\_%'"
                    " AND r.oid <> (SELECT relowner FROM pg_class"
                    " WHERE relname = 'secret_values' AND relnamespace = 'public'::regnamespace)"
                    " AND (has_column_privilege(r.oid, 'public.secret_values', 'wrapped_key', 'SELECT')"
                    " OR has_column_privilege(r.oid, 'public.secret_values', 'ciphertext', 'SELECT'))"
                    " ORDER BY rolname"
                )
            )
        ).scalars()
        assert list(roles) == [EXECUTOR_ROLE]


async def test_the_executor_role_decrypts_what_the_api_role_stored(executor_sessions):
    key = await register_test_key()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, b"correct horse battery staple")

    async with executor_sessions() as session:
        assert session.get_bind().url.username == EXECUTOR_ROLE
        value = await DatabaseSecretBackend(session, private_half=key).get(secret)

    assert value == SecretValue(b"correct horse battery staple")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO secret_usage (id, secret_id, tool) VALUES (gen_random_uuid(), :secret, 'run_command')",
        "UPDATE secret_usage SET tool = 'run_command' WHERE secret_id = :secret",
        "DELETE FROM secret_usage WHERE secret_id = :secret",
    ],
    ids=["insert", "update", "delete"],
)
async def test_the_api_role_cannot_forge_or_erase_a_use(sql: str):
    secret = await make_secret("DB_BACKUP_PASSWORD")
    async with SessionLocal() as session:
        await assert_denied(session, sql, {"secret": secret})


async def test_the_api_role_cannot_add_a_master_key():
    async with SessionLocal() as session:
        await assert_denied(
            session,
            "INSERT INTO vault_keys (id, algorithm, public_key) VALUES (gen_random_uuid(), 'x', '\\x00')",
        )


async def test_the_api_role_cannot_change_a_secrets_group():
    web = await make_group("Web")
    secret = await make_secret("DB_BACKUP_PASSWORD", await make_group("Databases"))
    async with SessionLocal() as session:
        await assert_denied(
            session, "UPDATE secrets SET server_group_id = :group WHERE id = :secret", {"group": web, "secret": secret}
        )


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO secrets (id, name, type) VALUES (gen_random_uuid(), 'FORGED', 'password')",
        "UPDATE secrets SET name = 'RENAMED' WHERE id = :secret",
        "DELETE FROM secrets WHERE id = :secret",
        "INSERT INTO secret_values (secret_id, vault_key_id, wrapped_key, ciphertext)"
        " VALUES (:secret, :key, '\\x00', '\\x00')",
        "UPDATE secret_values SET ciphertext = '\\x00' WHERE secret_id = :secret",
        "DELETE FROM secret_values WHERE secret_id = :secret",
        "INSERT INTO secret_grants (id, secret_id, tool) VALUES (gen_random_uuid(), :secret, 'run_command')",
        "UPDATE secret_grants SET tool = 'run_command' WHERE secret_id = :secret",
        "DELETE FROM secret_grants WHERE secret_id = :secret",
    ],
    ids=[f"{verb}-{table}" for table in ("secrets", "values", "grants") for verb in ("insert", "update", "delete")],
)
async def test_the_executor_role_cannot_write_secrets_values_or_grants(executor_sessions, sql: str):
    key_id = await registered_key_id()
    secret = await make_secret("DB_BACKUP_PASSWORD")
    async with executor_sessions() as session:
        await assert_denied(session, sql, {"secret": secret, "key": key_id})


async def test_the_executor_role_can_record_a_use(executor_sessions):
    db_01 = await make_server(await make_group("Databases"), "db-01")
    secret = await make_secret("DB_BACKUP_PASSWORD")

    async with executor_sessions() as session:
        await session.execute(
            text(
                "INSERT INTO secret_usage (id, secret_id, server_id, server_name, tool)"
                " VALUES (gen_random_uuid(), :secret, :server, 'db-01', 'run_command')"
            ),
            {"secret": secret, "server": db_01},
        )
        await session.commit()

    async with owner_session() as session:
        uses = (
            await session.execute(
                text("SELECT server_id, server_name, tool FROM secret_usage WHERE secret_id = :s"), {"s": secret}
            )
        ).all()
    assert [tuple(use) for use in uses] == [(db_01, "db-01", "run_command")]


async def test_a_canary_value_appears_nowhere_in_the_database():
    canary = b"mita40-canary-" + os.urandom(8).hex().encode()
    await register_test_key()
    db_01 = await make_server(await make_group("Databases"), "db-01")
    secret = await make_secret("DB_BACKUP_PASSWORD")
    await put_as_api(secret, canary)
    await grant(secret, server_id=db_01)
    async with owner_session() as session:
        await session.execute(
            text("INSERT INTO secret_usage (id, secret_id, server_id) VALUES (gen_random_uuid(), :s, :server)"),
            {"s": secret, "server": db_01},
        )
        await session.commit()

    forms = [
        canary.decode(),
        base64.b64encode(canary).decode(),
        base64.urlsafe_b64encode(canary).decode(),
        canary.hex(),
    ]
    async with owner_session() as session:
        for table in VAULT_TABLES:
            rows = list((await session.execute(text(f"SELECT t::text FROM {table} t"))).scalars())
            assert rows, f"{table} holds no row to search"
            for row in rows:
                for form in forms:
                    assert form not in row, f"a form of the canary appears in {table}"


async def test_only_the_executor_selects_platform_ssh_keys_sealed():
    async with SessionLocal() as session:
        await assert_denied(session, "SELECT sealed FROM platform_ssh_keys")
        await assert_denied(session, "SELECT * FROM platform_ssh_keys")
        await session.execute(text("SELECT id, public_key, origin, created_at FROM platform_ssh_keys"))

    async with owner_session() as session:
        roles = (
            await session.execute(
                text(
                    r"SELECT rolname FROM pg_roles r WHERE NOT r.rolsuper AND r.rolname NOT LIKE 'pg\_%'"
                    " AND r.oid <> (SELECT relowner FROM pg_class"
                    " WHERE relname = 'platform_ssh_keys' AND relnamespace = 'public'::regnamespace)"
                    " AND has_column_privilege(r.oid, 'public.platform_ssh_keys', 'sealed', 'SELECT')"
                    " ORDER BY rolname"
                )
            )
        ).scalars()
        assert list(roles) == [EXECUTOR_ROLE]


async def test_the_api_cannot_add_a_vault_openings_row():
    async with SessionLocal() as session:
        await assert_denied(
            session, "INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'ssh-key', 'backend')"
        )


@pytest.mark.parametrize("purpose", ["platform", "commands"])
async def test_a_second_key_row_of_a_purpose_is_refused(purpose: str):
    insert = (
        "INSERT INTO platform_ssh_keys (id, public_key, sealed, origin, purpose)"
        " VALUES (gen_random_uuid(), 'ssh-ed25519 AAAA probe', '\\x00', 'created', :purpose)"
    )
    other = "commands" if purpose == "platform" else "platform"
    # One transaction, rolled back: no row is left for the next test.
    async with owner_session() as session:
        await session.execute(text("DELETE FROM platform_ssh_keys"))
        await session.execute(text(insert), {"purpose": purpose})
        await session.execute(text(insert), {"purpose": other})
        with pytest.raises(IntegrityError) as exc:
            await session.execute(text(insert), {"purpose": purpose})
        await session.rollback()

    assert exc.value.orig.sqlstate == UNIQUE_VIOLATION
    assert "platform_ssh_keys_purpose_key" in str(exc.value.orig)


# Every route of the vault door that answers, with a body that names a row where it needs one.
OPENING_ROUTES = {
    "/internal/openings/ssh-key": None,
    "/internal/openings/desktop-password": {"account_id": str(uuid4())},
    "/internal/openings/channel-secret": {"channel_id": str(uuid4())},
    "/internal/openings/email-password": None,
    "/internal/openings/recording-key": {"session_id": str(uuid4())},
    "/internal/openings/model-key": None,
    "/internal/openings/embedding-key": None,
    "/internal/openings/totp-check": {"user_id": str(uuid4()), "code": "123456", "pending": False, "last_step": None},
    "/internal/command-account-check": {"server_id": str(uuid4())},
}
CALLER_TOKENS = {"backend": BACKEND_TOKEN, "collector": COLLECTOR_TOKEN, "logs": LOGS_TOKEN, "gateway": GATEWAY_TOKEN}


@pytest.mark.parametrize("platform_row", [True, False], ids=["beside-the-platform-key", "alone"])
async def test_no_vault_door_call_returns_the_commands_key(
    vault_door, executor_sessions, commands_ssh_key, platform_row: bool
):
    if not platform_row:
        # The vault_door fixture puts the session's platform key back for the next test.
        async with owner_session() as session:
            await session.execute(text("DELETE FROM platform_ssh_keys WHERE purpose = 'platform'"))
            await session.commit()
    public_body = commands_ssh_key.public_line.split()[1]

    async with vault_client(vault_app(executor_sessions)) as door:
        for caller, token in CALLER_TOKENS.items():
            for path, body in OPENING_ROUTES.items():
                response = await door.post(path, json=body, headers={"Authorization": f"Bearer {token}"})
                assert response.status_code in {200, 403, 404}, (caller, path, response.text)
                assert_no_form(commands_ssh_key.openssh, response.text, f"{path} as {caller} holds the commands key")
                assert public_body not in response.text, f"{path} as {caller} holds the commands key's public half"


async def test_only_the_executor_selects_the_commands_keys_blob(vault_door, executor_sessions, gateway_sessions):
    commands = "SELECT sealed FROM platform_ssh_keys WHERE purpose = 'commands'"
    async with SessionLocal() as session:
        await assert_denied(session, commands)
        line = await session.scalar(text("SELECT public_key FROM platform_ssh_keys WHERE purpose = 'commands'"))
        assert line is not None
    async with gateway_sessions() as session:
        await assert_denied(session, commands)
    for role in (COLLECTOR_ROLE, LOGS_ROLE):
        async with owner_session() as session:
            await session.execute(text(f"SET LOCAL ROLE {role}"))
            await assert_denied(session, commands)
    async with executor_sessions() as session:
        assert await session.scalar(text(commands))
