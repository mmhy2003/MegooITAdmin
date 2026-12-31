"""Start-up tests of the built image. They start nothing themselves: the image service set has built the image and
started it with its own database. They do not import the app or run Alembic."""

import asyncio
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import asyncpg
import httpx
import pytest

pytestmark = pytest.mark.docker

TESTS = Path(__file__).resolve().parent
VERSIONS = TESTS.parent / "migrations" / "versions"
FAILING_REVISION = TESTS / "fixtures" / "9999_fails.py"


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.fail(f"{name} is not set. Run: megoocolab-runner services run image -- uv run pytest -m docker")
    return value


def _head() -> str:
    return max(path.name[:4] for path in VERSIONS.glob("[0-9][0-9][0-9][0-9]_*.py"))


async def _fetch(sql: str, variable: str = "IMAGE_DATABASE_URL") -> list[asyncpg.Record]:
    url = _env(variable).replace("postgresql+asyncpg://", "postgresql://", 1)
    connection = await asyncpg.connect(url)
    try:
        return await connection.fetch(sql)
    finally:
        await connection.close()


async def test_the_container_migrates_on_start():
    versions = [row["version_num"] for row in await _fetch("SELECT version_num FROM alembic_version")]
    assert versions == [_head()]
    extensions = {row["extname"] for row in await _fetch("SELECT extname FROM pg_extension")}
    assert {"timescaledb", "vector"} <= extensions


async def test_api_health_responds():
    async with httpx.AsyncClient(base_url=_env("BACKEND_URL")) as client:
        response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_the_proxy_headers_are_honoured():
    async with httpx.AsyncClient(base_url=_env("BACKEND_URL")) as client:
        response = await client.get("/api/health/", headers={"X-Forwarded-Proto": "https"})
    assert response.status_code == 307
    assert response.headers["location"].startswith("https://")


async def test_the_api_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_API_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_api", False)]


async def test_the_collector_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_COLLECTOR_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_collector", False)]


async def test_the_logs_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_LOGS_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_logs", False)]


async def test_the_executor_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_EXECUTOR_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_executor", False)]


async def test_the_gateway_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_GATEWAY_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_gateway", False)]


async def test_the_agent_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_AGENT_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_agent", False)]


async def test_the_indexer_role_logs_in_and_is_not_a_superuser():
    sql = "SELECT current_user, rolsuper FROM pg_roles WHERE rolname = current_user"
    rows = await _fetch(sql, variable="IMAGE_INDEXER_DATABASE_URL")
    assert [tuple(row) for row in rows] == [("megooitadmin_indexer", False)]


def _url(credentials: str) -> str:
    return f"postgresql+asyncpg://{credentials}@db:5432/{_env('DB_NAME')}"


def _run_once(env: dict[str, str], *extra_args: str, command: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    """Runs a one-off container of the image on the image set's network, with the given environment. `extra_args` go
    to docker run, `command` after the image."""
    variables = [arg for name, value in env.items() for arg in ("-e", f"{name}={value}")]
    network = ["--network", _env("BACKEND_NETWORK")]
    return subprocess.run(
        ["docker", "run", "--rm", *network, *variables, *extra_args, _env("BACKEND_IMAGE"), *command],
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_it_refuses_to_serve_when_a_migration_fails():
    result = _run_once(
        {
            "DATABASE_URL": _url("megooitadmin_api:megooitadminapi"),
            "DATABASE_OWNER_URL": _url("megooitadmin:megooitadmin"),
        },
        "-v", f"{FAILING_REVISION}:/app/migrations/versions/9999_fails.py:ro",
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Applying database migrations..." in output
    assert "9999_fails: this migration fails on purpose" in output
    assert "Uvicorn running" not in output
    versions = [row["version_num"] for row in asyncio.run(_fetch("SELECT version_num FROM alembic_version"))]
    assert versions == [_head()]


def test_it_refuses_to_serve_as_any_other_role():
    owner = _url("megooitadmin:megooitadmin")
    result = _run_once({"DATABASE_URL": owner, "DATABASE_OWNER_URL": owner})
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Applying database migrations..." in output
    assert "DATABASE_URL must connect as megooitadmin_api" in output
    assert "Uvicorn running" not in output
    assert "megooitadmin:megooitadmin@" not in output




def test_the_image_runs_the_logs_worker():
    result = _run_once(
        {"DATABASE_URL": _url("megooitadmin_logs:megooitadminlogs")},
        "--entrypoint", "python",
        command=("-m", "app.logs.worker"),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "VALKEY_URL is not set" in output


# The vault door's tokens of the executor tests. Throwaways, never a real installation's tokens.
VAULT_TOKENS = {
    "VAULT_TOKEN_BACKEND": "image-vault-backend-token-not-a-secret",
    "VAULT_TOKEN_COLLECTOR": "image-vault-collector-token-not-a-secret",
    "VAULT_TOKEN_LOGS": "image-vault-logs-token-not-a-secret-0001",
    "VAULT_TOKEN_GATEWAY": "image-vault-gateway-token-not-a-secret",
    "VAULT_TOKEN_AGENT": "image-vault-agent-token-not-a-secret-0001",
    "VAULT_TOKEN_INDEXER": "image-vault-indexer-token-not-a-secret",
}


@pytest.fixture(scope="module")
def vault_key_volume():
    """One master key for every executor this module starts: a second start without the first one's file would find a
    registered key and refuse. Removed at the end."""
    name = f"{_env('MEGOO_SERVICES_PROJECT')}-vault-key"
    subprocess.run(["docker", "volume", "create", name], capture_output=True, timeout=60, check=True)
    yield name
    subprocess.run(["docker", "volume", "rm", "-f", name], capture_output=True, timeout=60)


def _executor_args(volume: str) -> list[str]:
    """docker run's arguments for the executor on the image set's network, before the image."""
    url = _url("megooitadmin_executor:megooitadminexecutor")
    tokens = [arg for variable, value in VAULT_TOKENS.items() for arg in ("-e", f"{variable}={value}")]
    return [
        "--network", _env("BACKEND_NETWORK"),
        # The alias the vault door's address is found from, as on the stack's vault network.
        "--network-alias", "vault-door", "-e", f"DATABASE_URL={url}", *tokens,
        "-v", f"{volume}:/var/lib/megooitadmin/vault", "--entrypoint", "python",
    ]


def _executor_name() -> str:
    return f"{_env('MEGOO_SERVICES_PROJECT')}-executor-probe"


Probe = Callable[..., subprocess.CompletedProcess[str]]


@contextmanager
def _running_executor(volume: str) -> Iterator[tuple[Probe, Callable[[], str]]]:
    """Starts the executor, waits until it answers health and yields (probe, logs). Removed afterwards."""
    name = _executor_name()

    def probe(*command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["docker", "exec", name, *command], capture_output=True, text=True, timeout=30)

    def logs() -> str:
        result = subprocess.run(["docker", "logs", name], capture_output=True, text=True, timeout=30)
        return result.stdout + result.stderr

    try:
        subprocess.run(
            [
                "docker", "run", "-d", "--name", name, *_executor_args(volume),
                _env("BACKEND_IMAGE"), "-m", "app.executor",
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        deadline = time.monotonic() + 60
        while probe("python", "-m", "app.executor.health").returncode != 0:
            if time.monotonic() > deadline:
                pytest.fail(f"The executor never answered health:\n{logs()}")
            time.sleep(1)
        yield probe, logs
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


def test_the_image_runs_the_executor_which_makes_its_master_key_and_answers_health(vault_key_volume):
    with _running_executor(vault_key_volume) as (probe, logs):
        name = _executor_name()
        assert probe("stat", "-c", "%a", "/var/lib/megooitadmin/vault/master.key").stdout.strip() == "600"
        output = logs()
        assert ":8100 (Press CTRL+C to quit)" in output, output
        assert ":8101 (Press CTRL+C to quit)" in output, output
        for value in VAULT_TOKENS.values():
            assert value not in output
        # A stop ends both doors well before Docker's 10 seconds run out and it kills the process (137).
        began = time.monotonic()
        subprocess.run(["docker", "stop", "-t", "10", name], capture_output=True, timeout=60, check=True)
        assert time.monotonic() - began < 10
        state = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", name],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout.split()
        assert state[0] == "false" and state[1] != "137", (state, logs())


def test_the_executor_refuses_to_start_without_vault_tokens():
    result = _run_once(
        {"DATABASE_URL": _url("megooitadmin_executor:megooitadminexecutor")},
        "--entrypoint", "python",
        command=("-m", "app.executor"),
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "VAULT_TOKEN_BACKEND must be set, at least 32 characters" in output
    assert "Uvicorn running" not in output


# The gateway's key in these tests. A throwaway, never a real installation's key.
GATEWAY_KEY = "image-gateway-session-key-not-a-secret-0"

# Asks POST /mcp on the gateway's core alias without a token, from inside the container, and prints the status.
_UNSIGNED_MCP = """
import urllib.error, urllib.request
request = urllib.request.Request("http://gateway-core:8200/mcp", data=b"{}", method="POST")
try:
    print(urllib.request.urlopen(request, timeout=5).status)
except urllib.error.HTTPError as error:
    print(error.code)
"""


def test_the_image_runs_the_gateway_which_answers_health():
    name = f"{_env('MEGOO_SERVICES_PROJECT')}-gateway-probe"

    def probe(*command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["docker", "exec", name, *command], capture_output=True, text=True, timeout=30)

    def logs() -> str:
        result = subprocess.run(["docker", "logs", name], capture_output=True, text=True, timeout=30)
        return result.stdout + result.stderr

    try:
        subprocess.run(
            [
                "docker", "run", "-d", "--name", name, "--network", _env("BACKEND_NETWORK"),
                # The aliases the gateway's listeners are found from, as on the stack's core and sandbox networks.
                "--network-alias", "gateway-core", "--network-alias", "gateway-sandbox",
                "-e", f"DATABASE_URL={_url('megooitadmin_gateway:megooitadmingateway')}",
                "-e", f"GATEWAY_SESSION_KEY={GATEWAY_KEY}",
                "--entrypoint", "python", _env("BACKEND_IMAGE"), "-m", "app.gateway",
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        deadline = time.monotonic() + 60
        while probe("python", "-m", "app.gateway.health").returncode != 0:
            if time.monotonic() > deadline:
                pytest.fail(f"The gateway never answered health:\n{logs()}")
            time.sleep(1)
        answer = probe("python", "-c", _UNSIGNED_MCP)
        assert answer.stdout.strip() == "401", (answer.stdout, answer.stderr, logs())
        output = logs()
        assert ":8200 (Press CTRL+C to quit)" in output, output
        assert GATEWAY_KEY not in output
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


def test_the_gateway_refuses_to_start_with_a_short_key():
    result = _run_once(
        {
            "DATABASE_URL": _url("megooitadmin_gateway:megooitadmingateway"),
            "GATEWAY_SESSION_KEY": "short-key0",
        },
        "--entrypoint", "python",
        command=("-m", "app.gateway"),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "GATEWAY_SESSION_KEY" in output
    assert "short-key0" not in output
    assert "Uvicorn running" not in output


# The relay's key and vault token, and the launcher's token, in these tests. Throwaways, never a real installation's.
RELAY_KEY = "image-relay-session-key-not-a-secret-000"
RELAY_VAULT_TOKEN = "image-vault-relay-token-not-a-secret-0001"
LAUNCHER_TOKEN = "image-launcher-token-not-a-secret-0000001"
DOCKER_SOCKET = "/var/run/docker.sock"


def _logs(name: str) -> str:
    result = subprocess.run(["docker", "logs", name], capture_output=True, text=True, timeout=30)
    return result.stdout + result.stderr


def _wait_for_health(name: str, module: str) -> None:
    """Polls `python -m <module>` inside the container until it gives 0, within 60 seconds."""
    deadline = time.monotonic() + 60
    while subprocess.run(
        ["docker", "exec", name, "python", "-m", module], capture_output=True, text=True, timeout=30
    ).returncode != 0:
        if time.monotonic() > deadline:
            pytest.fail(f"{name} never answered health:\n{_logs(name)}")
        time.sleep(1)


def test_the_relay_refuses_to_start_with_a_short_key():
    result = _run_once(
        {
            "DATABASE_URL": _url("megooitadmin_relay:megooitadminrelay"),
            "RELAY_SESSION_KEY": "short-key0",
        },
        "--entrypoint", "python",
        command=("-m", "app.relay"),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "RELAY_SESSION_KEY" in output
    assert "short-key0" not in output
    assert "Uvicorn running" not in output


def test_the_image_runs_the_relay_which_answers_health():
    name = f"{_env('MEGOO_SERVICES_PROJECT')}-relay-probe"
    try:
        subprocess.run(
            [
                "docker", "run", "-d", "--name", name, "--network", _env("BACKEND_NETWORK"),
                # The alias the relay's listener is found from, as on the stack's sandbox network.
                "--network-alias", "model-relay",
                "-e", f"DATABASE_URL={_url('megooitadmin_relay:megooitadminrelay')}",
                "-e", f"RELAY_SESSION_KEY={RELAY_KEY}", "-e", f"VAULT_TOKEN={RELAY_VAULT_TOKEN}",
                "--entrypoint", "python", _env("BACKEND_IMAGE"), "-m", "app.relay",
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        _wait_for_health(name, "app.relay.health")
        output = _logs(name)
        assert ":8400 (Press CTRL+C to quit)" in output, output
        assert RELAY_KEY not in output
        assert RELAY_VAULT_TOKEN not in output
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


def test_the_launcher_refuses_to_start_with_a_short_token():
    result = _run_once(
        {"LAUNCHER_TOKEN": "short-tok0"},
        "-v", f"{DOCKER_SOCKET}:{DOCKER_SOCKET}", "--entrypoint", "python",
        command=("-m", "app.launcher"),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "LAUNCHER_TOKEN" in output
    assert "short-tok0" not in output


def _launcher_project() -> str:
    """The Compose project the launcher tests give their launcher and its networks, apart from the image set's."""
    return f"{_env('MEGOO_SERVICES_PROJECT')}-launchercheck"


def _create_sandbox_network(project: str, *options: str) -> str:
    name = f"{project}_sandbox"
    subprocess.run(
        [
            "docker", "network", "create", "--internal", *options,
            "--label", f"com.docker.compose.project={project}", "--label", "com.docker.compose.network=sandbox", name,
        ],
        capture_output=True, text=True, timeout=60, check=True,
    )
    return name


def _launcher_args(project: str) -> list[str]:
    """docker run's arguments for the launcher as Compose runs it, before the image. The project label overrides the
    one the image carries, so the launcher finds the test's network."""
    return [
        "--user", "0:0", "--cap-drop", "ALL", "--read-only", "--security-opt", "no-new-privileges:true",
        "--label", f"com.docker.compose.project={project}", "-v", f"{DOCKER_SOCKET}:{DOCKER_SOCKET}",
        "-e", f"LAUNCHER_TOKEN={LAUNCHER_TOKEN}", "--entrypoint", "python",
    ]


def test_the_launcher_refuses_a_sandbox_network_with_an_address_on_the_host():
    project = _launcher_project()
    network = f"{project}_sandbox"
    try:
        _create_sandbox_network(project)
        result = subprocess.run(
            ["docker", "run", "--rm", *_launcher_args(project), _env("BACKEND_IMAGE"), "-m", "app.launcher"],
            capture_output=True, text=True, timeout=180,
        )
        output = result.stdout + result.stderr
        assert result.returncode == 1, output
        assert "Docker Engine 28" in output
        assert "make down" in output
        assert LAUNCHER_TOKEN not in output
    finally:
        subprocess.run(["docker", "network", "rm", network], capture_output=True, timeout=60)


def test_the_launcher_starts_on_an_isolated_network_and_answers_health():
    project = _launcher_project()
    sandbox, launch, name = f"{project}_sandbox", f"{project}_launch", f"{project}-launcher"
    leftover = ""
    try:
        _create_sandbox_network(project, "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated")
        subprocess.run(["docker", "network", "create", launch], capture_output=True, timeout=60, check=True)
        leftover = subprocess.run(
            ["docker", "create", "--label", f"megooitadmin.sandbox={project}", "python:3.13-slim"],
            capture_output=True, text=True, timeout=300, check=True,
        ).stdout.strip()
        subprocess.run(
            [
                "docker", "run", "-d", "--name", name, "--network", launch, "--network-alias", "launcher-door",
                *_launcher_args(project), _env("BACKEND_IMAGE"), "-m", "app.launcher",
            ],
            capture_output=True, text=True, timeout=60, check=True,
        )
        _wait_for_health(name, "app.launcher.health")
        # The start's sweep removed the sandbox an earlier start left.
        gone = subprocess.run(["docker", "inspect", leftover], capture_output=True, text=True, timeout=30)
        assert gone.returncode != 0, _logs(name)
        output = _logs(name)
        assert ":8300 (Press CTRL+C to quit)" in output, output
        assert LAUNCHER_TOKEN not in output
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
        if leftover:
            subprocess.run(["docker", "rm", "-f", leftover], capture_output=True, timeout=60)
        subprocess.run(["docker", "network", "rm", launch, sandbox], capture_output=True, timeout=60)


def test_the_launcher_without_a_docker_socket_says_where_to_set_it():
    result = _run_once({"LAUNCHER_TOKEN": LAUNCHER_TOKEN}, "--entrypoint", "python", command=("-m", "app.launcher"))
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "DOCKER_SOCKET" in output
    assert LAUNCHER_TOKEN not in output


def _container() -> str:
    """The id of the image set's backend container."""
    project = _env("MEGOO_SERVICES_PROJECT")
    container = subprocess.run(
        [
            "docker", "ps", "-q",
            "--filter", f"label=com.docker.compose.project={project}",
            "--filter", "label=com.docker.compose.service=backend",
            # The image carries the two labels above, so a container docker run starts from it has them too; only
            # Compose's own containers are numbered.
            "--filter", "label=com.docker.compose.container-number",
        ],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout.strip()
    assert container, f"No backend container in the Compose project {project}"
    return container


def _exec(*command: str) -> str:
    return subprocess.run(
        ["docker", "exec", _container(), *command], capture_output=True, text=True, timeout=30, check=True
    ).stdout.strip()


def test_the_server_holds_none_of_the_other_roles_urls():
    names = {entry.split("=", 1)[0] for entry in _exec("cat", "/proc/1/environ").split("\0") if entry}
    assert "DATABASE_URL" in names
    assert not names & {
        "DATABASE_OWNER_URL",
        "DATABASE_COLLECTOR_URL",
        "DATABASE_LOGS_URL",
        "DATABASE_EXECUTOR_URL",
        "DATABASE_GATEWAY_URL",
        "DATABASE_AGENT_URL",
        "DATABASE_INDEXER_URL",
    }


async def test_it_serves_without_the_auth_secret_key():
    # The image set's backend gets no AUTH_SECRET_KEY (tools/test-services/docker-compose.image.yml): the vault holds
    # every credential, and only the re-seal of an older install reads the key.
    names = {entry.split("=", 1)[0] for entry in _exec("cat", "/proc/1/environ").split("\0") if entry}
    assert "AUTH_SECRET_KEY" not in names
    async with httpx.AsyncClient(base_url=_env("BACKEND_URL")) as client:
        response = await client.get("/api/health")
    assert response.status_code == 200


async def test_it_serves_without_the_meilisearch_master_key():
    # The image set's backend gets no MEILI_MASTER_KEY: without it the entrypoint makes no search key, and the server
    # starts and answers.
    names = {entry.split("=", 1)[0] for entry in _exec("cat", "/proc/1/environ").split("\0") if entry}
    assert not names & {"MEILI_MASTER_KEY", "MEILI_KEY"}
    async with httpx.AsyncClient(base_url=_env("BACKEND_URL")) as client:
        response = await client.get("/api/health")
    assert response.status_code == 200


def test_the_log_of_a_fresh_install_holds_a_setup_code():
    logs = subprocess.run(["docker", "logs", _container()], capture_output=True, text=True, timeout=30, check=True)
    assert re.search(r"Setup code: [A-Z2-7]{4}(-[A-Z2-7]{4}){3}", logs.stdout + logs.stderr), logs.stdout + logs.stderr


def test_the_backend_starts_without_a_key_file():
    assert _exec("ls", "-A", "/var/lib/megooitadmin/ssh") == ""
    logs = subprocess.run(["docker", "logs", _container()], capture_output=True, text=True, timeout=30, check=True)
    assert "Checking the platform's SSH key" not in logs.stdout + logs.stderr


def test_public_key_prints_the_executors_keys_after_its_start(vault_key_volume):
    with _running_executor(vault_key_volume):
        line = _exec("python", "-m", "app.ssh.cli", "public-key")
        commands = _exec("python", "-m", "app.ssh.cli", "public-key", "--commands")
    assert re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+ megooitadmin", line), line
    assert re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+ megooitadmin-commands", commands), commands
    rows = asyncio.run(_fetch("SELECT purpose, public_key FROM platform_ssh_keys ORDER BY purpose"))
    assert [(row["purpose"], row["public_key"]) for row in rows] == [("commands", commands), ("platform", line)]


def test_the_image_holds_the_setup_script():
    code = "from app.ssh import setup; print(setup.ctl_version(), setup.script_text().splitlines()[0])"
    assert _exec("python", "-c", code) == "2 #!/bin/sh"


def test_the_executor_refuses_a_key_file_readable_by_others(tmp_path, vault_key_volume):
    key = tmp_path / "id_ed25519"
    key.write_text("not a key")
    key.chmod(0o644)
    result = subprocess.run(
        [
            "docker", "run", "--rm", *_executor_args(vault_key_volume),
            "-v", f"{key}:/var/lib/megooitadmin/ssh/id_ed25519:ro", _env("BACKEND_IMAGE"), "-m", "app.executor",
        ],
        capture_output=True, text=True, timeout=180,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "readable by others" in output
    assert "Uvicorn running" not in output
