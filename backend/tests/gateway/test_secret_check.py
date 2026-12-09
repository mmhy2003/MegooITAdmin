"""The secret check: every named secret against every target server, run on the gateway's role."""

from uuid import UUID

from conftest import owner_session
from sqlalchemy import text
from vault_helpers import make_group, make_secret, make_server

from app.gateway.secret_check import SecretRefusal, check_secrets


async def _grant(secret_id: UUID, server_id: UUID) -> None:
    async with owner_session() as session:
        await session.execute(
            text("INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :s, :v)"),
            {"s": secret_id, "v": server_id},
        )
        await session.commit()


async def _server() -> UUID:
    return await make_server(await make_group("web"), "web-1")


async def _check(sessions, names, server_ids):
    async with sessions() as session:
        return await check_secrets(session, names, server_ids)


async def test_a_name_that_does_not_exist_is_refused(clean_vault, gateway_sessions):
    server = await _server()
    assert await _check(gateway_sessions, ["nope"], [server]) == SecretRefusal("unknown_secret", server)


async def test_a_secret_without_an_env_var_is_refused(clean_vault, gateway_sessions):
    server = await _server()
    await _grant(await make_secret("db_pass"), server)
    assert await _check(gateway_sessions, ["db_pass"], [server]) == SecretRefusal("secret_not_exportable", server)


async def test_two_secrets_with_one_env_var_are_refused(clean_vault, gateway_sessions):
    server = await _server()
    await _grant(await make_secret("one", env_var="DB_PASS"), server)
    await _grant(await make_secret("two", env_var="DB_PASS"), server)
    assert await _check(gateway_sessions, ["one", "two"], [server]) == SecretRefusal("duplicate_env_var", server)


async def test_a_secret_not_allowed_on_the_server_is_refused(clean_vault, gateway_sessions):
    server = await _server()
    await make_secret("db_pass", env_var="DB_PASS")
    assert await _check(gateway_sessions, ["db_pass"], [server]) == SecretRefusal("secret_not_allowed", server)


async def test_a_name_matches_whatever_its_case(clean_vault, gateway_sessions):
    server = await _server()
    await _grant(await make_secret("DB_PASS", env_var="DB_PASS"), server)
    assert await _check(gateway_sessions, ["db_pass"], [server]) is None


async def test_the_refusal_names_the_server_without_the_grant(clean_vault, gateway_sessions):
    group = await make_group("web")
    first = await make_server(group, "web-1")
    second = await make_server(group, "web-2")
    await _grant(await make_secret("db_pass", env_var="DB_PASS"), first)
    refusal = await _check(gateway_sessions, ["db_pass"], [first, second])
    assert refusal == SecretRefusal("secret_not_allowed", second)


async def test_no_names_need_no_check(clean_vault, gateway_sessions):
    server = await _server()
    assert await _check(gateway_sessions, [], [server]) is None
