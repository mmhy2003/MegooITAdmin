"""The password step: `python -m app.core.db_roles` gives the API role LOGIN and the password of DATABASE_URL, the
collector role LOGIN and the password of DATABASE_COLLECTOR_URL, the logs role LOGIN and the password of
DATABASE_LOGS_URL, the executor role LOGIN and the password of DATABASE_EXECUTOR_URL, the gateway role LOGIN and the
password of DATABASE_GATEWAY_URL, the worker's role LOGIN and the password of DATABASE_AGENT_URL, the model relay's
role LOGIN and the password of DATABASE_RELAY_URL, and the indexer's role LOGIN and the password of
DATABASE_INDEXER_URL."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from conftest import ALEMBIC_INI, owner_session, upgrade_to_head
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.db_roles import (
    AGENT_ROLE,
    API_ROLE,
    COLLECTOR_ROLE,
    EXECUTOR_ROLE,
    GATEWAY_ROLE,
    INDEXER_ROLE,
    LOGS_ROLE,
    RELAY_ROLE,
    ApiRoleError,
    sync_agent_role_password,
    sync_api_role_password,
    sync_collector_role_password,
    sync_executor_role_password,
    sync_gateway_role_password,
    sync_indexer_role_password,
    sync_logs_role_password,
    sync_relay_role_password,
)

BACKEND = Path(__file__).resolve().parents[1]
# The API role's password in the test set of megoocolab.toml.
PASSWORD = "megooitadminapi"
# The collector role's password in the same set.
COLLECTOR_PASSWORD = "megooitadmincollector"
# The logs role's password in the same set.
LOGS_PASSWORD = "megooitadminlogs"
# The executor role's password in the same set.
EXECUTOR_PASSWORD = "megooitadminexecutor"
# The gateway role's password in the same set.
GATEWAY_PASSWORD = "megooitadmingateway"
# The worker's role's password in the same set.
AGENT_PASSWORD = "megooitadminagent"
# The model relay's role's password in the same set.
RELAY_PASSWORD = "megooitadminrelay"
# The indexer's role's password in the same set.
INDEXER_PASSWORD = "megooitadminindexer"


def _url(user: str, password: str) -> str:
    return make_url(os.environ["DATABASE_OWNER_URL"]).set(username=user, password=password).render_as_string(
        hide_password=False
    )


def _settings(
    database_url: str,
    database_collector_url: str | None = None,
    database_logs_url: str | None = None,
    database_executor_url: str | None = None,
    database_gateway_url: str | None = None,
    database_agent_url: str | None = None,
    database_relay_url: str | None = None,
    database_indexer_url: str | None = None,
) -> Settings:
    return Settings(
        database_url=database_url,
        database_owner_url=os.environ["DATABASE_OWNER_URL"],
        database_collector_url=database_collector_url,
        database_logs_url=database_logs_url,
        database_executor_url=database_executor_url,
        database_gateway_url=database_gateway_url,
        database_agent_url=database_agent_url,
        database_relay_url=database_relay_url,
        database_indexer_url=database_indexer_url,
    )


@pytest.fixture(autouse=True)
def restored_password(database_at_head):
    yield
    settings = _settings(
        _url(API_ROLE, PASSWORD),
        _url(COLLECTOR_ROLE, COLLECTOR_PASSWORD),
        _url(LOGS_ROLE, LOGS_PASSWORD),
        _url(EXECUTOR_ROLE, EXECUTOR_PASSWORD),
        _url(GATEWAY_ROLE, GATEWAY_PASSWORD),
        _url(AGENT_ROLE, AGENT_PASSWORD),
        _url(RELAY_ROLE, RELAY_PASSWORD),
        _url(INDEXER_ROLE, INDEXER_PASSWORD),
    )
    sync_api_role_password(settings)
    sync_collector_role_password(settings)
    sync_logs_role_password(settings)
    sync_executor_role_password(settings)
    sync_gateway_role_password(settings)
    sync_agent_role_password(settings)
    sync_relay_role_password(settings)
    sync_indexer_role_password(settings)


def _login(password: str, role: str = API_ROLE) -> str:
    async def run():
        url = make_url(_url(role, password)).set(drivername="postgresql")
        connection = await asyncpg.connect(url.render_as_string(hide_password=False))
        try:
            return await connection.fetchval("SELECT current_user")
        finally:
            await connection.close()

    return asyncio.run(run())


def _stored_password() -> str:
    async def run():
        async with owner_session() as session:
            sql = text("SELECT rolpassword FROM pg_authid WHERE rolname = :role")
            return (await session.execute(sql, {"role": API_ROLE})).scalar_one()

    return asyncio.run(run())


def test_after_the_step_the_api_role_logs_in_with_the_password_of_database_url():
    sync_api_role_password(_settings(_url(API_ROLE, PASSWORD)))
    assert _login(PASSWORD) == API_ROLE


def test_a_changed_password_works_and_the_old_one_is_refused():
    sync_api_role_password(_settings(_url(API_ROLE, PASSWORD)))
    sync_api_role_password(_settings(_url(API_ROLE, "changedpassword2")))
    assert _login("changedpassword2") == API_ROLE
    with pytest.raises(asyncpg.InvalidPasswordError):
        _login(PASSWORD)


def test_a_database_url_with_another_user_is_refused():
    with pytest.raises(ApiRoleError, match="DATABASE_URL must connect as megooitadmin_api"):
        sync_api_role_password(_settings(os.environ["DATABASE_OWNER_URL"]))


@pytest.mark.parametrize("password", ["", "pässword", "tab\tbed"])
def test_a_password_that_is_missing_or_not_printable_ascii_is_refused(password):
    with pytest.raises(ApiRoleError, match="DATABASE_URL"):
        sync_api_role_password(_settings(_url(API_ROLE, password)))


def test_the_stored_password_is_a_scram_verifier():
    sync_api_role_password(_settings(_url(API_ROLE, PASSWORD)))
    assert _stored_password().startswith("SCRAM-SHA-256$4096:")


def test_without_the_role_the_step_says_to_run_the_migrations():
    command.downgrade(Config(str(ALEMBIC_INI)), "0002")
    try:
        with pytest.raises(ApiRoleError, match=r"alembic upgrade head"):
            sync_api_role_password(_settings(_url(API_ROLE, PASSWORD)))
    finally:
        upgrade_to_head()


def test_the_module_exits_1_and_never_prints_the_url():
    owner_url = os.environ["DATABASE_OWNER_URL"]
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"],
        cwd=BACKEND,
        env={**os.environ, "DATABASE_URL": owner_url},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "DATABASE_URL must connect as megooitadmin_api" in result.stderr
    for output in (result.stdout, result.stderr):
        assert owner_url not in output
        assert "@localhost" not in output


def test_after_the_step_the_collector_role_logs_in():
    settings = _settings(_url(API_ROLE, PASSWORD), _url(COLLECTOR_ROLE, COLLECTOR_PASSWORD))
    assert sync_collector_role_password(settings) is True
    assert _login(COLLECTOR_PASSWORD, role=COLLECTOR_ROLE) == COLLECTOR_ROLE


def test_a_collector_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_COLLECTOR_URL must connect as megooitadmin_collector"):
        sync_collector_role_password(settings)


def test_without_the_collector_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_COLLECTOR_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "DATABASE_COLLECTOR_URL is not set" in result.stdout


def test_the_logs_role_gets_login_and_its_password():
    settings = _settings(_url(API_ROLE, PASSWORD), database_logs_url=_url(LOGS_ROLE, "changedlogspassword"))
    assert sync_logs_role_password(settings) is True
    assert _login("changedlogspassword", role=LOGS_ROLE) == LOGS_ROLE


def test_a_logs_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), database_logs_url=os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_LOGS_URL must connect as megooitadmin_logs"):
        sync_logs_role_password(settings)


def test_without_the_logs_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_LOGS_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert (
        "DATABASE_LOGS_URL is not set: megooitadmin_logs keeps no login, so the logs worker cannot sign in."
        in result.stdout
    )


def test_the_executor_role_gets_login_and_its_password():
    settings = _settings(_url(API_ROLE, PASSWORD), database_executor_url=_url(EXECUTOR_ROLE, "changedexecutorpassword"))
    assert sync_executor_role_password(settings) is True
    assert _login("changedexecutorpassword", role=EXECUTOR_ROLE) == EXECUTOR_ROLE


def test_an_executor_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), database_executor_url=os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_EXECUTOR_URL must connect as megooitadmin_executor"):
        sync_executor_role_password(settings)


def test_without_the_executor_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_EXECUTOR_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert (
        "DATABASE_EXECUTOR_URL is not set: megooitadmin_executor keeps no login, so the executor cannot sign in."
        in result.stdout
    )


def test_the_gateway_role_gets_login_and_its_password():
    settings = _settings(_url(API_ROLE, PASSWORD), database_gateway_url=_url(GATEWAY_ROLE, "changedgatewaypassword"))
    assert sync_gateway_role_password(settings) is True
    assert _login("changedgatewaypassword", role=GATEWAY_ROLE) == GATEWAY_ROLE


def test_a_gateway_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), database_gateway_url=os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_GATEWAY_URL must connect as megooitadmin_gateway"):
        sync_gateway_role_password(settings)


def test_without_the_gateway_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_GATEWAY_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert (
        "DATABASE_GATEWAY_URL is not set: megooitadmin_gateway keeps no login, so the gateway cannot sign in."
        in result.stdout
    )


def test_the_agent_role_gets_login_and_its_password():
    settings = _settings(_url(API_ROLE, PASSWORD), database_agent_url=_url(AGENT_ROLE, "changedagentpassword"))
    assert sync_agent_role_password(settings) is True
    assert _login("changedagentpassword", role=AGENT_ROLE) == AGENT_ROLE


def test_an_agent_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), database_agent_url=os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_AGENT_URL must connect as megooitadmin_agent"):
        sync_agent_role_password(settings)


def test_without_the_agent_url_the_role_is_left_as_it_is():
    settings = _settings(_url(API_ROLE, PASSWORD))
    assert sync_agent_role_password(settings) is False
    assert _login(AGENT_PASSWORD, role=AGENT_ROLE) == AGENT_ROLE


def test_the_step_sets_the_agent_roles_password():
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "Set the password of megooitadmin_agent." in result.stdout


def test_without_the_agent_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_AGENT_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert (
        "DATABASE_AGENT_URL is not set: megooitadmin_agent keeps no login, so the agent worker cannot sign in."
        in result.stdout
    )


def test_the_relay_role_gets_login_and_its_password():
    settings = _settings(_url(API_ROLE, PASSWORD), database_relay_url=_url(RELAY_ROLE, "changedrelaypassword"))
    assert sync_relay_role_password(settings) is True
    assert _login("changedrelaypassword", role=RELAY_ROLE) == RELAY_ROLE


def test_a_relay_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), database_relay_url=os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_RELAY_URL must connect as megooitadmin_relay"):
        sync_relay_role_password(settings)


def test_without_the_relay_url_the_role_is_left_as_it_is():
    settings = _settings(_url(API_ROLE, PASSWORD))
    assert sync_relay_role_password(settings) is False
    assert _login(RELAY_PASSWORD, role=RELAY_ROLE) == RELAY_ROLE


def test_the_step_sets_the_relay_roles_password():
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "Set the password of megooitadmin_relay." in result.stdout


def test_without_the_relay_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_RELAY_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert (
        "DATABASE_RELAY_URL is not set: megooitadmin_relay keeps no login, so the model relay cannot sign in."
        in result.stdout
    )


def test_the_indexer_role_gets_login_and_its_password():
    settings = _settings(_url(API_ROLE, PASSWORD), database_indexer_url=_url(INDEXER_ROLE, "changedindexerpassword"))
    assert sync_indexer_role_password(settings) is True
    assert _login("changedindexerpassword", role=INDEXER_ROLE) == INDEXER_ROLE


def test_an_indexer_url_with_another_user_is_refused():
    settings = _settings(_url(API_ROLE, PASSWORD), database_indexer_url=os.environ["DATABASE_OWNER_URL"])
    with pytest.raises(ApiRoleError, match="DATABASE_INDEXER_URL must connect as megooitadmin_indexer"):
        sync_indexer_role_password(settings)


def test_without_the_indexer_url_the_role_is_left_as_it_is():
    settings = _settings(_url(API_ROLE, PASSWORD))
    assert sync_indexer_role_password(settings) is False
    assert _login(INDEXER_PASSWORD, role=INDEXER_ROLE) == INDEXER_ROLE


def test_the_step_sets_the_indexer_roles_password():
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "Set the password of megooitadmin_indexer." in result.stdout


def test_without_the_indexer_url_the_step_says_so_and_exits_0():
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_INDEXER_URL"}
    result = subprocess.run(
        [sys.executable, "-m", "app.core.db_roles"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert (
        "DATABASE_INDEXER_URL is not set: megooitadmin_indexer keeps no login, so the indexer cannot sign in."
        in result.stdout
    )
