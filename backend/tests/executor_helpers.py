"""Shared helpers of the executor tests: stored secrets, the rows the executor wrote, requests, servers pinned to the
fake server, a fake server account without bash, and a client of the executor's door."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from types import EllipsisType
from typing import Any
from uuid import UUID, uuid4

from approvals_helpers import approve, make_approval, make_tool_call, make_user
from collector_helpers import pinned_server
from conftest import owner_session
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from vault_helpers import make_secret

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.executor.main import create_app
from app.executor.schemas import ExecutionRequest
from app.vault import keys
from app.vault.backend import DatabaseSecretBackend
from app.vault.value import SecretValue

server = pinned_server
# The door's token in tests. Never a real installation's token.
DOOR_TOKEN = "t" * 40


async def stored_secret(
    name: str,
    value: bytes,
    *,
    server_id: UUID | None = None,
    env_var: str | None | EllipsisType = ...,
    group_id: UUID | None = None,
) -> UUID:
    """A secret with its value put through the API's role, exported as env_var (its name unless told otherwise) and
    allowed on server_id when one is given. A platform secret when group_id is None."""
    secret = await make_secret(name, group_id, env_var=name if env_var is ... else env_var)
    async with SessionLocal() as session:
        await DatabaseSecretBackend(session).put(secret, SecretValue(value))
        await session.commit()
    if server_id is not None:
        async with owner_session() as session:
            await session.execute(
                text("INSERT INTO secret_grants (id, secret_id, server_id) VALUES (gen_random_uuid(), :s, :server)"),
                {"s": secret, "server": server_id},
            )
            await session.commit()
    return secret


async def audit_rows(action: str) -> list[Any]:
    """The events with this action, oldest first, read as the owner."""
    async with owner_session() as session:
        rows = await session.execute(
            text(
                "SELECT action, result, result_detail, context, target_id FROM audit_log"
                " WHERE action = :action ORDER BY seq"
            ),
            {"action": action},
        )
        return list(rows)


async def usage_rows(secret_id: UUID) -> list[Any]:
    """The secret's secret_usage rows, read as the owner."""
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT secret_id, server_id, server_name, tool FROM secret_usage WHERE secret_id = :s"),
            {"s": secret_id},
        )
        return list(rows)


async def approved(
    server_id: UUID | None,
    command: str = "true",
    secrets: Iterable[str] = (),
    kind: str = "command",
    risk_class: str = "change",
) -> tuple[UUID, UUID]:
    """A tool call of a new person and its approval for this server, command and secret names, approved by that
    person (with a second factor for the destructive class). Returns (tool_call_id, approval_id)."""
    person = await make_user(f"asker-{uuid4()}@example.com")
    tool_call_id = await make_tool_call(person, risk_class=risk_class)
    approval_id = await make_approval(
        tool_call_id, server_id, command, tuple(secrets), risk_class=risk_class, kind=kind
    )
    await approve(approval_id, person, second_factor=risk_class == "destructive")
    return tool_call_id, approval_id


def ask(
    server_id: UUID,
    command: str = "true",
    secrets: Iterable[str] = (),
    *,
    tool_call_id: UUID,
    approval_id: UUID | None = None,
    allowlist_id: UUID | None = None,
    **fields: Any,
) -> ExecutionRequest:
    return ExecutionRequest(
        server_id=server_id,
        command=command,
        secrets=list(secrets),
        tool_call_id=tool_call_id,
        approval_id=approval_id,
        allowlist_id=allowlist_id,
        **fields,
    )


async def approved_ask(
    server_id: UUID, command: str = "true", secrets: Iterable[str] = (), **fields: Any
) -> ExecutionRequest:
    """A request on an approval made and approved for exactly this server, command and secret names."""
    tool_call_id, approval_id = await approved(server_id, command, secrets)
    return ask(server_id, command, secrets, tool_call_id=tool_call_id, approval_id=approval_id, **fields)


async def approved_body(server_id: UUID, command: str = "true", secrets: Iterable[str] = (), **fields: Any) -> dict:
    """The door's JSON body of approved_ask."""
    request = await approved_ask(server_id, command, secrets, **fields)
    return request.model_dump(mode="json", exclude_none=True)


@contextmanager
def without_bash(fake_server, user: str = "ops") -> Iterator[None]:
    """Hides bash on the fake server, with the account's login shell set to sh for the while. Every account's login
    shell is bash, and sshd starts each command through it, so bash can be hidden only for an account whose shell is
    sh."""
    assert fake_server.exec("readlink", "-f", "/bin/bash").stdout.strip() == "/usr/bin/bash"
    changed = fake_server.exec("usermod", "-s", "/bin/sh", user)
    assert changed.returncode == 0, changed.stderr
    try:
        with fake_server.hidden("/usr/bin/bash"):
            yield
    finally:
        restored = fake_server.exec("usermod", "-s", "/bin/bash", user)
        assert restored.returncode == 0, restored.stderr


def door_app(executor_sessions, token: str | None = DOOR_TOKEN):
    """The executor's door with this token, its role's sessions and this run's master key."""
    settings = get_settings().model_copy(update={"executor_token": token})
    return create_app(settings, sessions=executor_sessions, private_half=keys.load_key_file())


def door_client(app) -> AsyncClient:
    """A client of the door that calls from 127.0.0.1."""
    return AsyncClient(transport=ASGITransport(app, client=("127.0.0.1", 50000)), base_url="http://test")


def bearer(token: str = DOOR_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
