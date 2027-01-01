"""The API role megooitadmin_api, the collector role megooitadmin_collector, the logs role megooitadmin_logs, the
executor role megooitadmin_executor, the gateway role megooitadmin_gateway, the agent worker's role megooitadmin_agent,
the model relay's role megooitadmin_relay and the indexer's role megooitadmin_indexer, and the entrypoint step that
gives them their passwords.

Migrations 0003, 0009, 0012, 0020, 0024, 0036 and 0042 create the roles without login.
`python -m app.core.db_roles` runs after `alembic upgrade head`, as the owner. It gives the API role LOGIN and the
password of DATABASE_URL, then the collector role LOGIN and the password of DATABASE_COLLECTOR_URL, then the logs role
LOGIN and the password of DATABASE_LOGS_URL, then the executor role LOGIN and the password of DATABASE_EXECUTOR_URL,
then the gateway role LOGIN and the password of DATABASE_GATEWAY_URL, then the worker's role LOGIN and the password of
DATABASE_AGENT_URL, then the relay's role LOGIN and the password of DATABASE_RELAY_URL, then the indexer's role LOGIN
and the password of DATABASE_INDEXER_URL; without one of the last seven variables its role is left as it is. Each
password is sent as a SCRAM-SHA-256 verifier, as psql's \\password does, so the plain password never reaches the
database or its log."""

import asyncio
import base64
import hashlib
import hmac
import os
import re
import sys

from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings

API_ROLE = "megooitadmin_api"
COLLECTOR_ROLE = "megooitadmin_collector"
LOGS_ROLE = "megooitadmin_logs"
EXECUTOR_ROLE = "megooitadmin_executor"
AGENT_ROLE = "megooitadmin_agent"
GATEWAY_ROLE = "megooitadmin_gateway"
RELAY_ROLE = "megooitadmin_relay"
INDEXER_ROLE = "megooitadmin_indexer"
SCRAM_ITERATIONS = 4096
UNDEFINED_OBJECT = "42704"
# Only base64, digits, $ and :, so the verifier is safe between the quotes of ALTER ROLE.
_VERIFIER = re.compile(r"SCRAM-SHA-256\$[0-9]+:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+")


class ApiRoleError(RuntimeError):
    """A role's password cannot be set. The message names the variable and never holds a URL."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def scram_verifier(password: str, salt: bytes | None = None, iterations: int = SCRAM_ITERATIONS) -> str:
    salt = os.urandom(16) if salt is None else salt
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    stored_key = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server_key = hmac.digest(salted, b"Server Key", "sha256")
    return f"SCRAM-SHA-256${iterations}:{_b64(salt)}${_b64(stored_key)}:{_b64(server_key)}"


def _password(database_url: str, role: str, variable: str) -> str:
    try:
        url = make_url(database_url)
    except ArgumentError:
        raise ApiRoleError(f"{variable} is not a database URL") from None
    if url.username != role:
        raise ApiRoleError(f"{variable} must connect as {role}")
    password = url.password or ""
    if not password:
        raise ApiRoleError(f"{variable} has no password for {role}")
    if not (password.isascii() and password.isprintable()):
        raise ApiRoleError(f"the password in {variable} must be printable ASCII")
    return password


async def _set_password(owner_url: str, role: str, verifier: str) -> None:
    engine = create_async_engine(owner_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            # exec_driver_sql, not text(): text() would read ":<base64>" inside the verifier as a bind parameter.
            await connection.exec_driver_sql(f"ALTER ROLE {role} WITH LOGIN PASSWORD '{verifier}'")
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == UNDEFINED_OBJECT:
            raise ApiRoleError(
                f"the role {role} does not exist: run the migrations (alembic upgrade head) first"
            ) from None
        raise
    finally:
        await engine.dispose()


def _settings() -> Settings:
    try:
        return get_settings()
    except ValidationError:
        raise ApiRoleError("DATABASE_URL is not set") from None


def _sync(settings: Settings, database_url: str, role: str, variable: str) -> None:
    password = _password(database_url, role, variable)
    if not settings.database_owner_url:
        raise ApiRoleError(f"DATABASE_OWNER_URL is not set: the password of {role} is set as the owner")
    verifier = scram_verifier(password)
    if not _VERIFIER.fullmatch(verifier):
        raise ApiRoleError("the SCRAM verifier has an unexpected shape")
    asyncio.run(_set_password(settings.database_owner_url, role, verifier))


def sync_api_role_password(settings: Settings | None = None) -> None:
    """Gives the API role LOGIN and the password of DATABASE_URL, connected with DATABASE_OWNER_URL. Sync, like
    Alembic's commands: it runs its own event loop."""
    settings = settings or _settings()
    _sync(settings, settings.database_url, API_ROLE, "DATABASE_URL")


def sync_collector_role_password(settings: Settings | None = None) -> bool:
    """Gives the collector role LOGIN and the password of DATABASE_COLLECTOR_URL. False, and nothing changes, when the
    variable is not set."""
    settings = settings or _settings()
    if not settings.database_collector_url:
        return False
    _sync(settings, settings.database_collector_url, COLLECTOR_ROLE, "DATABASE_COLLECTOR_URL")
    return True


def sync_logs_role_password(settings: Settings | None = None) -> bool:
    """Gives the logs role LOGIN and the password of DATABASE_LOGS_URL. False, and nothing changes, when the variable
    is not set."""
    settings = settings or _settings()
    if not settings.database_logs_url:
        return False
    _sync(settings, settings.database_logs_url, LOGS_ROLE, "DATABASE_LOGS_URL")
    return True


def sync_executor_role_password(settings: Settings | None = None) -> bool:
    """Gives the executor role LOGIN and the password of DATABASE_EXECUTOR_URL. False, and nothing changes, when the
    variable is not set."""
    settings = settings or _settings()
    if not settings.database_executor_url:
        return False
    _sync(settings, settings.database_executor_url, EXECUTOR_ROLE, "DATABASE_EXECUTOR_URL")
    return True


def sync_gateway_role_password(settings: Settings | None = None) -> bool:
    """Gives the gateway role LOGIN and the password of DATABASE_GATEWAY_URL. False, and nothing changes, when the
    variable is not set."""
    settings = settings or _settings()
    if not settings.database_gateway_url:
        return False
    _sync(settings, settings.database_gateway_url, GATEWAY_ROLE, "DATABASE_GATEWAY_URL")
    return True


def sync_agent_role_password(settings: Settings | None = None) -> bool:
    """Gives the agent worker's role LOGIN and the password of DATABASE_AGENT_URL. False, and nothing changes, when
    the variable is not set."""
    settings = settings or _settings()
    if not settings.database_agent_url:
        return False
    _sync(settings, settings.database_agent_url, AGENT_ROLE, "DATABASE_AGENT_URL")
    return True


def sync_relay_role_password(settings: Settings | None = None) -> bool:
    """Gives the model relay's role LOGIN and the password of DATABASE_RELAY_URL. False, and nothing changes, when
    the variable is not set."""
    settings = settings or _settings()
    if not settings.database_relay_url:
        return False
    _sync(settings, settings.database_relay_url, RELAY_ROLE, "DATABASE_RELAY_URL")
    return True


def sync_indexer_role_password(settings: Settings | None = None) -> bool:
    """Gives the indexer's role LOGIN and the password of DATABASE_INDEXER_URL. False, and nothing changes, when the
    variable is not set."""
    settings = settings or _settings()
    if not settings.database_indexer_url:
        return False
    _sync(settings, settings.database_indexer_url, INDEXER_ROLE, "DATABASE_INDEXER_URL")
    return True


def main() -> int:
    role = API_ROLE
    try:
        sync_api_role_password()
        print(f"Set the password of {API_ROLE}.")
        role = COLLECTOR_ROLE
        collector_set = sync_collector_role_password()
        role = LOGS_ROLE
        logs_set = sync_logs_role_password()
        role = EXECUTOR_ROLE
        executor_set = sync_executor_role_password()
        role = GATEWAY_ROLE
        gateway_set = sync_gateway_role_password()
        role = AGENT_ROLE
        agent_set = sync_agent_role_password()
        role = RELAY_ROLE
        relay_set = sync_relay_role_password()
        role = INDEXER_ROLE
        indexer_set = sync_indexer_role_password()
    except ApiRoleError as exc:
        print(f"Could not set the password of {role}: {exc}", file=sys.stderr)
        return 1
    if collector_set:
        print(f"Set the password of {COLLECTOR_ROLE}.")
    else:
        print(
            f"DATABASE_COLLECTOR_URL is not set: {COLLECTOR_ROLE} keeps no login, so the collector cannot sign in."
        )
    if logs_set:
        print(f"Set the password of {LOGS_ROLE}.")
    else:
        print(f"DATABASE_LOGS_URL is not set: {LOGS_ROLE} keeps no login, so the logs worker cannot sign in.")
    if executor_set:
        print(f"Set the password of {EXECUTOR_ROLE}.")
    else:
        print(f"DATABASE_EXECUTOR_URL is not set: {EXECUTOR_ROLE} keeps no login, so the executor cannot sign in.")
    if gateway_set:
        print(f"Set the password of {GATEWAY_ROLE}.")
    else:
        print(f"DATABASE_GATEWAY_URL is not set: {GATEWAY_ROLE} keeps no login, so the gateway cannot sign in.")
    if agent_set:
        print(f"Set the password of {AGENT_ROLE}.")
    else:
        print(f"DATABASE_AGENT_URL is not set: {AGENT_ROLE} keeps no login, so the agent worker cannot sign in.")
    if relay_set:
        print(f"Set the password of {RELAY_ROLE}.")
    else:
        print(f"DATABASE_RELAY_URL is not set: {RELAY_ROLE} keeps no login, so the model relay cannot sign in.")
    if indexer_set:
        print(f"Set the password of {INDEXER_ROLE}.")
    else:
        print(f"DATABASE_INDEXER_URL is not set: {INDEXER_ROLE} keeps no login, so the indexer cannot sign in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
