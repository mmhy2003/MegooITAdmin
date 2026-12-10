"""The executor's door (PRD §10.3): one route for executions, behind a shared token, and shut while no token is set.
The health route needs no token. The door serves no documentation."""

import logging
import socket
import uuid
from contextlib import asynccontextmanager

import pytest
from conftest import owner_session
from executor_helpers import DOOR_TOKEN, approved_body, bearer, door_app, door_client, server, stored_secret
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.executor import __main__ as process
from app.executor import health
from app.executor.main import create_app, exec_address
from app.vault.crypto import generate_master_key

ANSWER = {
    "execution_id",
    "kind",
    "error",
    "exit_status",
    "output",
    "output_bytes",
    "truncated",
    "timed_out",
    "shell",
    "duration_ms",
}


async def _denied() -> list:
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT result, host(source_ip) AS ip FROM audit_log WHERE action = 'executor.access_denied'")
        )
        return list(rows)


@pytest.mark.parametrize("token", [None, ""], ids=["unset", "empty"])
async def test_no_token_set_gives_503_and_no_event(executor, executor_sessions, fake_server, token):
    target = await server(fake_server, "web-01")
    async with door_client(door_app(executor_sessions, token)) as client:
        for headers in ({}, bearer(""), bearer()):
            response = await client.post(
                "/internal/executions", json={"server_id": str(target.id), "command": "true"}, headers=headers
            )
            assert (response.status_code, response.json()) == (503, {"detail": "no_caller_configured"})
    assert await _denied() == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {DOOR_TOKEN}"},
        {"Authorization": f"Bearer {DOOR_TOKEN} "},
    ],
    ids=["missing", "wrong", "basic", "trailing-space"],
)
async def test_a_wrong_token_gives_401_and_access_denied(executor_door, headers):
    response = await executor_door.post("/internal/executions", json={"server_id": str(uuid.uuid4())}, headers=headers)

    assert (response.status_code, response.json()) == (401, {"detail": "invalid_token"})
    [denied] = await _denied()
    assert (denied.result, denied.ip) == ("failure", "127.0.0.1")


def test_a_short_token_stops_the_start(executor_sessions):
    def start(token: str):
        settings = get_settings().model_copy(update={"executor_token": token})
        return create_app(settings, sessions=executor_sessions, private_half=generate_master_key())

    with pytest.raises(RuntimeError, match="EXECUTOR_TOKEN"):
        start("t" * 31)
    assert start("t" * 32) is not None


async def test_health_needs_no_token(executor_door):
    response = await executor_door.get("/internal/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


@pytest.mark.parametrize(
    "error",
    [OSError("connection refused"), OperationalError("SELECT 1", {}, OSError("the database is down"))],
    ids=["os", "sqlalchemy"],
)
async def test_health_without_the_database_gives_503(caplog, error):
    @asynccontextmanager
    async def unreachable():
        raise error
        yield

    settings = get_settings().model_copy(update={"executor_token": DOOR_TOKEN})
    app = create_app(settings, sessions=unreachable, private_half=generate_master_key())
    with caplog.at_level(logging.ERROR, logger="app.executor"):
        async with door_client(app) as client:
            response = await client.get("/internal/health")

    assert (response.status_code, response.json()) == (503, {"detail": "database_unavailable"})
    assert "the database could not be reached" in caplog.text


async def test_a_request_runs_through_the_door(executor_door, fake_server):
    target = await server(fake_server, "web-01")

    response = await executor_door.post(
        "/internal/executions", json=await approved_body(target.id, "echo hi"), headers=bearer()
    )

    assert response.status_code == 200, response.text
    answer = response.json()
    assert set(answer) == ANSWER
    assert (answer["exit_status"], answer["output"], answer["timed_out"]) == (0, "hi\n", False)


async def test_refusals_answer_their_status_and_reason(executor_door, fake_server):
    target = await server(fake_server, "web-01")
    await stored_secret("KNOWN", b"correct horse battery staple", server_id=target.id)

    # Refused before the execution's row: the basis is not looked at.
    basis = {"tool_call_id": str(uuid.uuid4()), "approval_id": str(uuid.uuid4())}

    async def post(**body):
        response = await executor_door.post("/internal/executions", json={**basis, **body}, headers=bearer())
        return response.status_code, response.json()

    assert await post(server_id=str(uuid.uuid4()), command="true") == (404, {"detail": "server_not_found"})
    assert await post(server_id=str(target.id), command="true", secrets=["KNOWN", "NOPE"]) == (
        409,
        {"detail": "unknown_secret"},
    )
    status, _ = await post(server_id=str(target.id), command="true", extra=1)
    assert status == 422
    assert await post(server_id=str(target.id), command="true", timeout_seconds=3601) == (
        422,
        {"detail": "timeout_too_long"},
    )


async def test_the_door_serves_no_documentation(executor_door):
    for path in ("/docs", "/redoc", "/openapi.json"):
        response = await executor_door.get(path)
        assert response.status_code == 404, path


def test_exec_address_is_the_address_that_reaches_the_database():
    assert exec_address("postgresql+asyncpg://u:p@127.0.0.1:5432/x") == "127.0.0.1"
    assert exec_address("postgresql+asyncpg://u:p@127.0.0.1/x") == "127.0.0.1"


@pytest.fixture
def clear_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_main_stops_with_status_1_on_a_short_token(monkeypatch, clear_settings):
    monkeypatch.setenv("EXECUTOR_TOKEN", "t" * 31)
    get_settings.cache_clear()

    started = []

    async def start():
        started.append(True)

    monkeypatch.setattr(process, "_start", start)
    with pytest.raises(SystemExit) as stopped:
        process.main()
    assert stopped.value.code == 1
    assert started == []


def test_health_is_1_when_nothing_listens(monkeypatch, clear_settings):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("EXECUTOR_PORT", str(port))
    get_settings.cache_clear()

    assert health.main() == 1


def test_health_is_1_when_the_database_host_does_not_resolve(monkeypatch, clear_settings):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@nowhere.invalid:5432/x")
    get_settings.cache_clear()

    assert health.main() == 1
