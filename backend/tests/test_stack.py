"""Checks of the whole Compose stack, through Caddy. They start nothing themselves: the stack service set has
built the stack from this checkout through docker-compose.build.yml and waited until every service was healthy."""

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
import urllib.parse
import zipfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pyotp
import pytest
import yaml
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect
from websockets.typing import Origin

import sandbox_probe
from conftest import FAULT_RECORD, FaultRow
from incident import staged
from app.gateway import tokens as gateway_tokens
from app.relay import tokens as relay_tokens

pytestmark = pytest.mark.stack

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "docker-compose.yml"
TEST_MEILI_FILE = ROOT / "tools" / "test-services" / "docker-compose.meilisearch.yml"
BUILD_FILE = ROOT / "docker-compose.build.yml"
FAKE_SERVER_FILE = ROOT / "tools" / "fake-server" / "docker-compose.stack.yml"
FAKE_DESKTOP_FILE = ROOT / "tools" / "fake-desktop" / "docker-compose.stack.yml"
# SANDBOXES=on adds the launcher, the model relay and their networks; the stack set always runs them.
SANDBOXES_FILE = ROOT / "docker-compose.sandboxes.yml"
SANDBOX_STACK_FILE = ROOT / "tools" / "sandbox" / "docker-compose.stack.yml"
DOCKER_SOCKET = "/var/run/docker.sock"
CADDYFILE = ROOT / "caddy" / "Caddyfile"
GHCR = "ghcr.io/mmhy2003/megooitadmin-"
RUN = "megoocolab-runner services run stack -- uv run pytest -m stack"
NETWORKS = {
    "caddy": {"edge"},
    "frontend": {"edge"},
    "backend": {"edge", "core", "servers", "desktop", "vault"},
    "collector": {"core", "servers", "vault"},
    "logs": {"core", "servers", "vault"},
    # The execution door listens on exec only, the vault door on vault only; servers reaches the managed servers.
    "executor": {"exec", "servers", "vault"},
    # MCP answers on core and sandbox only. On exec the gateway reaches the executor's door, on vault the vault door,
    # on model_egress the decision model; it listens on none of them.
    "gateway": {"core", "sandbox", "exec", "vault", "model_egress"},
    # The agent worker: the gateway on core, the vault door on vault for provider keys, the models on model_egress.
    "agent": {"core", "vault", "model_egress"},
    # The indexer: the database and Meilisearch on core, the vault door on vault for redaction.
    "indexer": {"core", "vault"},
    "db": {"core", "exec"},
    "valkey": {"core"},
    "meilisearch": {"core"},
    "guacd": {"desktop", "desktop_egress"},
}
SANDBOXED_NETWORKS = {
    **NETWORKS,
    # The worker also reaches the launcher's door on launch.
    "agent": NETWORKS["agent"] | {"launch"},
    # The launcher's door listens on launch only; it starts sandboxes through the Docker socket.
    "launcher": {"launch"},
    # The relay answers sandboxes on sandbox, reads sessions on core, opens keys on vault and reaches the models on
    # relay_egress.
    "relay": {"sandbox", "core", "vault", "relay_egress"},
}


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.fail(f"{name} is not set. Run: {RUN}")
    return value


def _compose(*args: str) -> subprocess.CompletedProcess[str]:
    command = ["docker", "compose", "-p", _env("MEGOO_SERVICES_PROJECT"), "-f", str(COMPOSE_FILE), "-f", str(BUILD_FILE), *args]
    return subprocess.run(command, capture_output=True, text=True, timeout=120)


def _compose_with_fake_server(*args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
    # The stack set also runs the fake server, which only docker-compose.stack.yml declares.
    project = _env("MEGOO_SERVICES_PROJECT")
    command = ["docker", "compose", "-p", project, "-f", str(COMPOSE_FILE), "-f", str(BUILD_FILE), "-f", str(FAKE_SERVER_FILE), *args]
    return subprocess.run(command, input=input, capture_output=True, text=True, timeout=120)


@cache
def _model() -> dict:
    result = _compose("config", "--format", "json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@cache
def _declared() -> dict:
    # The file as written: the normalised model leaves out networks no service joins yet, such as sandbox.
    result = _compose("config", "--no-interpolate", "--no-normalize", "--format", "json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _sandboxed_config(*args: str) -> dict:
    project = _env("MEGOO_SERVICES_PROJECT")
    files = ["-f", str(COMPOSE_FILE), "-f", str(BUILD_FILE), "-f", str(SANDBOXES_FILE)]
    result = subprocess.run(
        ["docker", "compose", "-p", project, *files, "config", *args, "--format", "json"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@cache
def _sandboxed_model() -> dict:
    # An install with SANDBOXES=on. _model() and _declared() stay the view of an install without it.
    return _sandboxed_config()


@cache
def _sandboxed_declared() -> dict:
    return _sandboxed_config("--no-interpolate", "--no-normalize")


def _running(service: str) -> dict:
    # A service only the sandboxes files declare, found by its Compose labels.
    project = _env("MEGOO_SERVICES_PROJECT")
    listed = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
         "--filter", f"label=com.docker.compose.service={service}"],
        capture_output=True, text=True, timeout=30,
    )
    assert listed.returncode == 0, listed.stderr
    [container] = listed.stdout.split()
    inspected = subprocess.run(["docker", "inspect", container], capture_output=True, text=True, timeout=30)
    assert inspected.returncode == 0, inspected.stderr
    return json.loads(inspected.stdout)[0]


def _get(path: str, headers: dict[str, str] | None = None) -> httpx.Response:
    with httpx.Client(base_url=_env("STACK_URL"), timeout=10) as client:
        return client.get(path, headers=headers)


def test_api_health_answers_ok_through_caddy():
    response = _get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# The tests run in file order on one fresh database per run: the first one needs the install unclaimed, the
# `owner` fixture claims it, and the sign-out test comes last because it ends the owner's session.
@pytest.mark.parametrize("path", ["/", "/no-such-page"])
def test_before_setup_every_page_redirects_to_setup(path):
    response = _get(path)
    assert response.status_code == 307
    assert response.headers["location"].endswith("/setup")


OWNER_EMAIL = "owner@stack.invalid"
OWNER_PASSWORD = "correct horse battery staple"
# The owner fixture's authenticator secret and the step its confirming code used: the secret is a canary.
ENROLMENT: dict[str, str | int] = {}


@pytest.fixture(scope="module")
def owner():
    """A client signed in as the Owner: setup with the code from the host, then an enrolled authenticator."""
    result = _compose("exec", "-T", "backend", "python", "-m", "app.auth.cli", "setup-code")
    assert result.returncode == 0, result.stderr
    match = re.search(r"Setup code: (\S+)", result.stdout)
    assert match, result.stdout
    with httpx.Client(base_url=_env("STACK_URL"), timeout=10) as client:
        setup = {"code": match[1], "name": "Stack Owner", "email": OWNER_EMAIL, "password": OWNER_PASSWORD}
        response = client.post("/api/auth/setup", json=setup)
        assert response.status_code == 200, response.text
        response = client.post("/api/auth/mfa/enrol", json={})
        assert response.status_code == 200, response.text
        ENROLMENT["secret"] = response.json()["secret"]
        now = time.time()
        ENROLMENT["step"] = int(now) // 30
        code = pyotp.TOTP(ENROLMENT["secret"]).at(now)
        response = client.post("/api/auth/mfa/enrol/confirm", json={"code": code})
        assert response.status_code == 200, response.text
        yield client


@pytest.mark.parametrize("path", ["/", "/servers"])
def test_the_frontend_serves_its_pages_through_caddy(owner, path):
    response = owner.get(path)
    assert response.status_code == 200
    assert "MegooITAdmin" in response.text


def test_an_unknown_api_path_gets_the_backends_json_404():
    response = _get("/api/no-such-route")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_an_unknown_page_gets_the_frontends_404_page(owner):
    response = owner.get("/no-such-page")
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_the_cookie_is_secure_behind_https(owner):
    login = {"email": OWNER_EMAIL, "password": OWNER_PASSWORD}
    with httpx.Client(base_url=_env("STACK_URL"), timeout=10) as client:
        response = client.post("/api/auth/login", json=login, headers={"X-Forwarded-Proto": "https"})
    assert response.status_code == 200, response.text
    assert re.search(r";\s*secure(;|$)", response.headers["set-cookie"], re.IGNORECASE), response.headers["set-cookie"]


def test_caddy_passes_the_upstream_proxys_forwarded_proto_on():
    response = _get("/api/health/", headers={"X-Forwarded-Proto": "https"})
    assert response.status_code == 307
    assert response.headers["location"].startswith("https://")


def test_the_stack_has_exactly_its_thirteen_services():
    assert set(_model()["services"]) == set(NETWORKS)


def test_only_caddy_publishes_a_port():
    services = _model()["services"]
    assert {name for name, service in services.items() if service.get("ports")} == {"caddy"}
    assert [port["target"] for port in services["caddy"]["ports"]] == [80]


def test_each_service_is_only_on_its_own_networks():
    for name, networks in NETWORKS.items():
        assert set(_model()["services"][name]["networks"]) == networks, name


def test_core_exec_sandbox_desktop_and_vault_are_internal_and_edge_servers_and_the_egress_networks_are_not():
    networks = _declared()["networks"]
    assert set(networks) == {
        "edge", "core", "servers", "exec", "sandbox", "desktop", "desktop_egress", "vault", "model_egress"
    }
    internal = {name for name, network in networks.items() if network.get("internal")}
    assert internal == {"core", "exec", "sandbox", "desktop", "vault"}


def test_the_vault_network_holds_exactly_the_executor_and_its_six_callers():
    services = _model()["services"]
    assert {name for name, service in services.items() if "vault" in service["networks"]} == {
        "backend", "collector", "logs", "gateway", "agent", "indexer", "executor"
    }


def test_the_model_egress_network_holds_exactly_the_gateway_and_the_agent_worker():
    services = _model()["services"]
    holders = {name for name, service in services.items() if "model_egress" in service["networks"]}
    assert holders == {"gateway", "agent"}


def test_with_sandboxes_each_service_is_only_on_its_own_networks():
    services = _sandboxed_model()["services"]
    assert set(services) == set(SANDBOXED_NETWORKS)
    for name, networks in SANDBOXED_NETWORKS.items():
        assert set(services[name]["networks"]) == networks, name


def test_with_sandboxes_launch_is_internal_and_sandbox_is_isolated():
    networks = _sandboxed_declared()["networks"]
    assert networks["launch"].get("internal") is True
    assert networks["sandbox"].get("internal") is True
    # No address on the Docker host: a sandbox reaches none of the host's services (Docker Engine 28 or newer).
    assert networks["sandbox"]["driver_opts"] == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
    assert not networks["relay_egress"].get("internal")


def test_with_sandboxes_only_the_launcher_mounts_the_docker_socket():
    services = _sandboxed_model()["services"]
    launcher = services["launcher"]
    [mount] = launcher["volumes"]
    assert (mount["type"], mount["source"], mount["target"]) == ("bind", DOCKER_SOCKET, DOCKER_SOCKET)
    # Some Compose versions leave the long syntax's default out of the model, so the file says false and the model
    # never says true.
    assert mount.get("bind", {}).get("create_host_path") is not True
    [written] = _written(SANDBOXES_FILE)["launcher"]["volumes"]
    assert written["bind"] == {"create_host_path": False}
    mounting = {
        name for name, service in services.items()
        if any(DOCKER_SOCKET in (v.get("source", ""), v.get("target", "")) for v in service.get("volumes", []))
    }
    assert mounting == {"launcher"}
    assert launcher["user"] == "0:0"
    assert launcher["cap_drop"] == ["ALL"]
    assert launcher["read_only"] is True
    assert launcher["security_opt"] == ["no-new-privileges:true"]
    forbidden = {"DATABASE_URL", "GATEWAY_SESSION_KEY", "RELAY_SESSION_KEY", "VALKEY_URL"}
    held = {name for name in launcher.get("environment") or {} if name in forbidden or name.startswith("VAULT_")}
    assert held == set()


def test_with_sandboxes_the_vault_network_holds_the_executor_and_its_seven_callers():
    services = _sandboxed_model()["services"]
    assert {name for name, service in services.items() if "vault" in service["networks"]} == {
        "backend", "collector", "logs", "gateway", "agent", "indexer", "relay", "executor"
    }


def test_with_sandboxes_launch_holds_the_worker_and_the_launcher_and_relay_egress_only_the_relay():
    services = _sandboxed_model()["services"]
    assert {name for name, service in services.items() if "launch" in service["networks"]} == {"agent", "launcher"}
    assert {name for name, service in services.items() if "relay_egress" in service["networks"]} == {"relay"}


def test_without_the_sandboxes_file_the_stack_is_todays():
    services = _model()["services"]
    assert len(services) == 13
    assert set(services) == set(NETWORKS)
    assert not any(
        DOCKER_SOCKET in (v.get("source", ""), v.get("target", ""))
        for service in services.values() for v in service.get("volumes", [])
    )
    networks = _declared()["networks"]
    assert "driver_opts" not in networks["sandbox"]
    assert not {"launch", "relay_egress"} & set(networks)


def test_the_sandboxes_file_runs_only_the_backend_image():
    services = _written(SANDBOXES_FILE)
    # The agent images are in the profile agents, only pulled: the launcher starts them as sandboxes.
    started = {name: service for name, service in services.items() if "agents" not in service.get("profiles", [])}
    assert {name for name, service in started.items() if "image" in service} == {"launcher", "relay"}
    for name in ("launcher", "relay"):
        assert services[name]["image"] == f"{GHCR}backend:${{MEGOOITADMIN_VERSION:-latest}}", name
    assert {name for name, service in services.items() if "build" in service} == set()
    # The stack set runs them on the image it built, and builds the probe agent and the test agent under local names.
    stack = _written(SANDBOX_STACK_FILE)
    for name in ("launcher", "relay"):
        assert stack[name]["image"] == "megooitadmin-backend:${MEGOOITADMIN_VERSION:-dev}", name
        assert stack[name]["pull_policy"] == "never", name
    assert stack["probe-agent"]["build"] == "./tools/sandbox/probe-agent"
    assert stack["probe-agent"]["image"] == "megooitadmin-probe-agent:${MEGOOITADMIN_VERSION:-dev}"
    assert stack["probe-agent"]["network_mode"] == "none"
    assert stack["test-agent"]["build"] == "./tools/sandbox/test-agent"
    assert stack["test-agent"]["image"] == "megooitadmin-test-agent:${MEGOOITADMIN_VERSION:-dev}"
    assert stack["test-agent"]["network_mode"] == "none"
    assert stack["launcher"]["environment"]["LAUNCHER_TEST_AGENT"] == "true"


def test_vault_door_resolves_to_the_executors_address_on_vault():
    container = _compose("ps", "-q", "executor").stdout.strip()
    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container],
        capture_output=True, text=True, timeout=30,
    )
    assert inspected.returncode == 0, inspected.stderr
    address = json.loads(inspected.stdout)[f"{_env('MEGOO_SERVICES_PROJECT')}_vault"]["IPAddress"]
    assert address
    resolve = "import socket; print(socket.gethostbyname('vault-door'))"
    for service in ("executor", "backend"):
        result = _compose("exec", "-T", service, "python", "-c", resolve)
        assert result.returncode == 0, (service, result.stderr)
        assert result.stdout.strip() == address, service


def test_only_the_executor_mounts_the_ssh_key_volume_writable():
    # The executor's takeover reads the old key file once into the vault, then deletes it.
    services = _model()["services"]
    volumes = [v for v in services["executor"]["volumes"] if v["source"] == "ssh_key"]
    assert [(v["type"], v["source"], v["target"]) for v in volumes] == [("volume", "ssh_key", "/var/lib/megooitadmin/ssh")]
    assert volumes[0].get("read_only", False) is False
    others = {name for name, service in services.items() if name != "executor" and any(v["source"] == "ssh_key" for v in service.get("volumes", []))}
    assert others == set()
    assert "ssh_key" in _model()["volumes"]


def test_the_old_key_folder_is_empty():
    result = _compose("exec", "-T", "executor", "ls", "-A", "/var/lib/megooitadmin/ssh")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_the_backend_and_guacd_share_the_desktop_drive_volume_and_no_other_service_mounts_it():
    services = _model()["services"]
    drive = ("volume", "desktop_drive", "/var/lib/megooitadmin/drive")
    for name in ("backend", "guacd"):
        assert drive in [(v["type"], v["source"], v["target"]) for v in services[name]["volumes"]], name
    mounting = {
        name for name, service in services.items()
        if any(v["source"] == "desktop_drive" for v in service.get("volumes", []))
    }
    assert mounting == {"backend", "guacd"}
    assert services["backend"]["environment"]["DESKTOP_DRIVE_DIR"] == "/var/lib/megooitadmin/drive"


def test_only_the_executor_mounts_the_vault_key_volume():
    services = _model()["services"]
    vault = ("volume", "vault_key", "/var/lib/megooitadmin/vault")
    assert vault in [(v["type"], v["source"], v["target"]) for v in services["executor"]["volumes"]]
    mounting = {
        name for name, service in services.items()
        if any(v["source"] == "vault_key" for v in service.get("volumes", []))
    }
    assert mounting == {"executor"}
    assert "vault_key" in _model()["volumes"]


def test_guacd_runs_as_the_backends_user_id():
    assert _model()["services"]["guacd"]["user"] == "10001:10001"


def test_docker_compose_yml_holds_no_fake_server_and_no_fake_desktop():
    assert not {"fake-server", "fake-desktop"} & set(_declared()["services"])


def _written(path: Path) -> dict:
    return yaml.safe_load(path.read_text())["services"]


def test_docker_compose_yml_pulls_the_two_release_images_and_builds_nothing():
    services = _written(COMPOSE_FILE)
    for name in ("backend", "frontend"):
        assert services[name]["image"] == f"{GHCR}{name}:${{MEGOOITADMIN_VERSION:-latest}}"
    for name in ("collector", "logs", "executor", "gateway", "agent", "indexer"):
        assert services[name]["image"] == f"{GHCR}backend:${{MEGOOITADMIN_VERSION:-latest}}", name
    assert {name for name, service in services.items() if "build" in service} == set()


def test_the_build_overlay_builds_exactly_the_two_images_under_local_names():
    services = _written(BUILD_FILE)
    assert set(services) == {"backend", "frontend", "collector", "logs", "executor", "gateway", "agent", "indexer"}
    # The workers, the executor and the gateway run the image the backend service builds, and never pull it.
    for name in ("collector", "logs", "executor", "gateway", "agent", "indexer"):
        assert services.pop(name) == {"image": "megooitadmin-backend:${MEGOOITADMIN_VERSION:-dev}", "pull_policy": "never"}, name
    for name, service in services.items():
        assert service["build"] == f"./{name}"
        assert service["image"] == f"megooitadmin-{name}:${{MEGOOITADMIN_VERSION:-dev}}"
        assert "/" not in service["image"].split(":")[0]  # no registry


def test_the_stack_runs_the_images_it_built_under_its_own_tag():
    project = _env("MEGOO_SERVICES_PROJECT")
    for name in ("backend", "frontend", "collector", "logs", "executor", "gateway", "agent", "indexer"):
        image = "frontend" if name == "frontend" else "backend"
        container = _compose("ps", "-q", name).stdout.strip()
        inspected = subprocess.run(
            ["docker", "inspect", "--format", "{{.Config.Image}}", container], capture_output=True, text=True, timeout=30
        )
        assert inspected.stdout.strip() == f"megooitadmin-{image}:{project}", name


def _environ_of(service: str) -> dict[str, str]:
    result = _compose("exec", "-T", service, "cat", "/proc/1/environ")
    assert result.returncode == 0, result.stderr
    return dict(item.split("=", 1) for item in result.stdout.split("\0") if "=" in item)


def test_the_collector_runs_the_backends_image_as_its_own_role():
    collector = _model()["services"]["collector"]
    assert collector["entrypoint"] == ["python", "-m", "app.collector"]
    # Names and booleans only, so a failure never prints a password.
    for variables in (collector["environment"], _environ_of("collector")):
        assert variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_collector:") is True
        assert not set(variables) & {"AUTH_SECRET_KEY", "DATABASE_OWNER_URL", "DATABASE_COLLECTOR_URL"}
    assert {name: d["condition"] for name, d in collector["depends_on"].items()} == {
        "backend": "service_healthy",
        "valkey": "service_healthy",
        "executor": "service_healthy",
    }
    assert collector["healthcheck"]["test"] == ["CMD", "python", "-m", "app.collector.health"]


def test_the_logs_worker_runs_the_backends_image_as_its_own_role():
    logs = _model()["services"]["logs"]
    assert logs["entrypoint"] == ["python", "-m", "app.logs.worker"]
    # Names and booleans only, so a failure never prints a password.
    for variables in (logs["environment"], _environ_of("logs")):
        assert variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_logs:") is True
        assert variables.get("VALKEY_URL") == "valkey://valkey:6379/0"
        assert variables.get("LOG_STREAM_MAX_LINES_PER_SECOND") == "2000"
        assert not set(variables) & {"AUTH_SECRET_KEY", "DATABASE_OWNER_URL", "DATABASE_COLLECTOR_URL", "DATABASE_LOGS_URL"}
    assert {name: d["condition"] for name, d in logs["depends_on"].items()} == {
        "backend": "service_healthy",
        "valkey": "service_healthy",
        "executor": "service_healthy",
    }
    assert logs["healthcheck"]["test"] == ["CMD", "python", "-m", "app.logs.worker.health"]


def test_the_executor_runs_the_backends_image_as_its_own_role():
    executor = _model()["services"]["executor"]
    assert executor["entrypoint"] == ["python", "-m", "app.executor"]
    # Names and booleans only, so a failure never prints a password or the token.
    for variables in (executor["environment"], _environ_of("executor")):
        assert variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_executor:") is True
        assert not set(variables) & {"AUTH_SECRET_KEY", "DATABASE_OWNER_URL", "DATABASE_EXECUTOR_URL"}
    assert {name: d["condition"] for name, d in executor["depends_on"].items()} == {"backend": "service_healthy"}
    assert executor["healthcheck"]["test"] == ["CMD", "python", "-m", "app.executor.health"]


def test_the_gateway_runs_the_backends_image_as_its_own_role():
    gateway = _model()["services"]["gateway"]
    assert gateway["entrypoint"] == ["python", "-m", "app.gateway"]
    # Names and booleans only, so a failure never prints a password or the key.
    for variables in (gateway["environment"], _environ_of("gateway")):
        assert variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_gateway:") is True
        assert variables.get("VALKEY_URL") == "valkey://valkey:6379/0"
        assert not set(variables) & {"AUTH_SECRET_KEY", "DATABASE_OWNER_URL", "DATABASE_GATEWAY_URL"}
        assert not {variable for variable in variables if variable.startswith("VAULT_TOKEN_")}
    # Its own vault door token, compared, never printed.
    assert (_environ_of("gateway").get("VAULT_TOKEN") == _env("VAULT_TOKEN_GATEWAY")) is True
    # It does not wait for the executor: while the door does not answer, the model is silent (vault_unavailable).
    assert {name: d["condition"] for name, d in gateway["depends_on"].items()} == {"backend": "service_healthy"}
    assert gateway["healthcheck"]["test"] == ["CMD", "python", "-m", "app.gateway.health"]
    assert not gateway.get("volumes")


def test_the_agent_worker_runs_the_backends_image_as_its_own_role():
    agent = _model()["services"]["agent"]
    assert agent["entrypoint"] == ["python", "-m", "app.agents.worker"]
    # Names and booleans only, so a failure never prints a password, a token or the key.
    for variables in (agent["environment"], _environ_of("agent")):
        assert variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_agent:") is True
        assert variables.get("VALKEY_URL") == "valkey://valkey:6379/0"
        assert variables.get("GATEWAY_URL") == "http://gateway-core:8200"
        assert not set(variables) & {"AUTH_SECRET_KEY", "DATABASE_OWNER_URL", "DATABASE_AGENT_URL", "EXECUTOR_TOKEN"}
        assert not {variable for variable in variables if variable.startswith("VAULT_TOKEN_")}
    assert {name: d["condition"] for name, d in agent["depends_on"].items()} == {
        "backend": "service_healthy",
        "valkey": "service_healthy",
    }
    assert agent["healthcheck"]["test"] == ["CMD", "python", "-m", "app.agents.worker.health"]
    assert not agent.get("volumes")


def test_the_agent_worker_answers_health():
    assert _compose("exec", "-T", "agent", "python", "-m", "app.agents.worker.health").returncode == 0


def test_the_indexer_runs_the_backends_image_as_its_own_role():
    indexer = _model()["services"]["indexer"]
    assert indexer["entrypoint"] == ["python", "-m", "app.indexer.start"]
    # Names and booleans only, so a failure never prints a password, a token or a key.
    for variables in (indexer["environment"], _environ_of("indexer")):
        assert variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_indexer:") is True
        assert variables.get("MEILI_URL") == "http://meilisearch:7700"
        held = set(variables) & {"AUTH_SECRET_KEY", "DATABASE_OWNER_URL", "DATABASE_INDEXER_URL", "EXECUTOR_TOKEN"}
        assert held == set()
        assert not {variable for variable in variables if variable.startswith("VAULT_TOKEN_")}
    assert {name: d["condition"] for name, d in indexer["depends_on"].items()} == {
        "backend": "service_healthy",
        "executor": "service_healthy",
        "meilisearch": "service_healthy",
    }
    assert indexer["healthcheck"]["test"] == ["CMD", "python", "-m", "app.indexer.health"]
    assert not indexer.get("volumes")


def test_neither_the_backend_nor_the_indexer_holds_the_master_key():
    # Names and booleans only, so a failure never prints a key. The running process, not the container's settings: each
    # service gets the master key at its start, works its own key out of it and drops it.
    held = {service: _environ_of(service) for service in ("backend", "indexer")}
    for service, variables in held.items():
        names = set(variables)
        assert "MEILI_KEY" in names, service
        assert "MEILI_MASTER_KEY" not in names, service
        assert (_env("MEILI_MASTER_KEY") in variables.values()) is False, service
    assert (held["backend"]["MEILI_KEY"] == held["indexer"]["MEILI_KEY"]) is False


def test_only_meilisearch_the_backend_and_the_indexer_get_the_master_key():
    holders = {
        service for service, declared in _model()["services"].items()
        if "MEILI_MASTER_KEY" in (declared.get("environment") or {})
    }
    assert holders == {"meilisearch", "backend", "indexer"}


def test_the_backend_does_not_wait_for_meilisearch():
    backend = _model()["services"]["backend"]
    assert backend["environment"]["MEILI_URL"] == "http://meilisearch:7700"
    assert set(backend["depends_on"]) == {"db", "valkey"}


def test_meilisearch_runs_in_production_mode_and_keeps_its_data_in_meili_data():
    meilisearch = _model()["services"]["meilisearch"]
    assert meilisearch["environment"]["MEILI_ENV"] == "production"
    assert meilisearch["environment"]["MEILI_NO_ANALYTICS"] == "true"
    assert [(v["type"], v["source"], v["target"]) for v in meilisearch["volumes"]] == [
        ("volume", "meili_data", "/meili_data")
    ]
    assert "meili_data" in _model()["volumes"]


def test_meilisearchs_data_folder_carries_its_version():
    # A later version then starts in an empty folder, which the indexer fills, instead of refusing an older one. The
    # backend tests run the version the stack runs.
    stack, tests = (_written(path)["meilisearch"] for path in (COMPOSE_FILE, TEST_MEILI_FILE))
    image, version = stack["image"].split(":")
    assert image == "getmeili/meilisearch"
    assert re.fullmatch(r"v\d+\.\d+\.\d+", version), version
    assert stack["environment"]["MEILI_DB_PATH"] == f"/meili_data/{version}"
    assert tests["image"] == stack["image"]
    assert tests["environment"]["MEILI_DB_PATH"] == stack["environment"]["MEILI_DB_PATH"]


def test_only_the_gateway_and_the_agent_worker_hold_the_session_key():
    # Compared, never printed: the worker signs the session tokens the gateway checks.
    for service in ("gateway", "agent"):
        assert (_environ_of(service).get("GATEWAY_SESSION_KEY") == _env("GATEWAY_SESSION_KEY")) is True, service
    holders = {
        service for service, declared in _model()["services"].items()
        if "GATEWAY_SESSION_KEY" in (declared.get("environment") or {})
    }
    assert holders == {"gateway", "agent"}


def test_the_gateway_answers_health():
    assert _compose("exec", "-T", "gateway", "python", "-m", "app.gateway.health").returncode == 0


VAULT_TOKENS = {
    "backend": "VAULT_TOKEN_BACKEND",
    "collector": "VAULT_TOKEN_COLLECTOR",
    "logs": "VAULT_TOKEN_LOGS",
    "gateway": "VAULT_TOKEN_GATEWAY",
    "agent": "VAULT_TOKEN_AGENT",
    "indexer": "VAULT_TOKEN_INDEXER",
}


def test_each_caller_holds_only_its_own_vault_token():
    # Names and booleans only, so a failure never prints a token.
    for service, name in VAULT_TOKENS.items():
        variables = _environ_of(service)
        assert (variables.get("VAULT_TOKEN") == _env(name)) is True, service
        assert variables.get("VAULT_DOOR_URL") == "http://vault-door:8101", service
        assert not {variable for variable in variables if variable.startswith("VAULT_TOKEN_")}, service


def test_only_the_executor_holds_the_six_vault_tokens():
    variables = _environ_of("executor")
    for name in VAULT_TOKENS.values():
        assert (variables.get(name) == _env(name)) is True, name
    assert "VAULT_TOKEN" not in variables
    holders = {
        service for service, declared in _model()["services"].items()
        if any(variable.startswith("VAULT_TOKEN_") for variable in declared.get("environment") or {})
    }
    assert holders == {"executor"}


def test_the_collector_the_logs_worker_and_the_indexer_wait_for_a_healthy_executor():
    for service in ("collector", "logs", "indexer"):
        assert _model()["services"][service]["depends_on"]["executor"]["condition"] == "service_healthy", service


def test_the_executor_answers_health_on_both_doors():
    assert _compose("exec", "-T", "executor", "python", "-m", "app.executor.health").returncode == 0
    probe = (
        "import urllib.request; "
        "print(urllib.request.urlopen('http://vault-door:8101/internal/health', timeout=3).status)"
    )
    result = _compose("exec", "-T", "backend", "python", "-c", probe)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "200"


def test_the_backend_waits_for_a_healthy_database():
    assert _model()["services"]["backend"]["depends_on"]["db"]["condition"] == "service_healthy"


def test_the_backend_waits_for_a_healthy_valkey_and_has_its_url():
    backend = _model()["services"]["backend"]
    assert backend["depends_on"]["valkey"]["condition"] == "service_healthy"
    assert backend["environment"]["VALKEY_URL"] == "valkey://valkey:6379/0"


def test_the_backend_has_the_log_streams_idle_minutes():
    assert _model()["services"]["backend"]["environment"]["LOG_STREAM_IDLE_MINUTES"] == "30"


def test_the_backend_has_the_process_view_idle_minutes():
    assert _environ_of("backend")["PROCESS_VIEW_IDLE_MINUTES"] == "30"


def test_valkey_keeps_an_append_only_file_in_valkey_data():
    valkey = _model()["services"]["valkey"]
    assert valkey["command"] == ["valkey-server", "--appendonly", "yes"]
    assert [(v["type"], v["source"], v["target"]) for v in valkey["volumes"]] == [("volume", "valkey_data", "/data")]
    assert "valkey_data" in _model()["volumes"]
    result = _compose("exec", "-T", "valkey", "valkey-cli", "CONFIG", "GET", "appendonly")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["appendonly", "yes"]


FANOUT_PROBE = """
import asyncio, uuid
from datetime import UTC, datetime
from app.core.valkey import valkey_client
from app.metrics.fanout import publish, subscribe
from app.metrics.samples import Reading, Sample

async def main():
    client = valkey_client()
    sample = Sample(time=datetime.now(UTC), server_id=uuid.uuid4(), readings=(Reading(metric="cpu.used_percent", value=12.5),))
    async with subscribe(client, [sample.server_id]) as samples:
        await publish(client, sample)
        received = await asyncio.wait_for(anext(samples), 5)
    await client.aclose()
    print("received" if received == sample else "different")

asyncio.run(main())
"""


def test_a_sample_published_in_the_backend_reaches_a_subscriber_there():
    result = _compose("exec", "-T", "backend", "python", "-c", FANOUT_PROBE)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "received"


def test_caddy_waits_for_a_healthy_backend_and_frontend():
    depends_on = _model()["services"]["caddy"]["depends_on"]
    assert {name: d["condition"] for name, d in depends_on.items()} == {
        "backend": "service_healthy",
        "frontend": "service_healthy",
    }


def test_the_database_has_a_healthcheck_and_the_named_volume():
    db = _model()["services"]["db"]
    assert db["healthcheck"]["test"]
    assert [(volume["type"], volume["source"]) for volume in db["volumes"]] == [("volume", "db_data")]
    assert "db_data" in _model()["volumes"]


def test_every_service_restarts_has_a_healthcheck_and_no_fixed_container_name():
    for name, service in (_model()["services"] | _sandboxed_model()["services"]).items():
        assert service["restart"] == "unless-stopped", name
        assert service["healthcheck"]["test"], name
        assert "container_name" not in service, name
    project = _env("MEGOO_SERVICES_PROJECT")
    for name in ("probe-agent", "test-agent", "launcher", "relay"):
        container = _running(name)
        assert container["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped", name
        assert container["Config"]["Healthcheck"]["Test"], name
        assert container["State"]["Health"]["Status"] == "healthy", name
        assert container["Name"].startswith(f"/{project}-{name}-"), name


def _resolves(service: str, host: str) -> bool:
    commands = {
        "caddy": ["getent", "hosts", host],
        "frontend": ["node", "-e", f"require('dns').lookup('{host}', (error) => process.exit(error ? 1 : 0))"],
        "backend": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
        "collector": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
        "logs": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
        "executor": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
        "gateway": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
        "agent": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
        "indexer": ["python", "-c", f"import socket; socket.gethostbyname('{host}')"],
    }
    return _compose("exec", "-T", service, *commands[service]).returncode == 0


# The True cases prove the lookup itself works in that container, so a False means "no route", not "no tool".
@pytest.mark.parametrize(
    ("service", "host", "expected"),
    [
        ("caddy", "backend", True),
        ("caddy", "db", False),
        ("frontend", "caddy", True),
        ("frontend", "db", False),
        ("backend", "db", True),
        ("backend", "valkey", True),
        ("caddy", "valkey", False),
        ("frontend", "valkey", False),
        ("collector", "db", True),
        ("collector", "valkey", True),
        ("frontend", "collector", False),
        ("logs", "db", True),
        ("logs", "valkey", True),
        ("frontend", "logs", False),
        ("executor", "db", True),
        ("executor", "valkey", False),
        ("gateway", "db", True),
        ("agent", "db", True),
        ("agent", "valkey", True),
        ("agent", "gateway-core", True),
        ("agent", "executor-door", False),
        ("indexer", "db", True),
        ("indexer", "meilisearch", True),
        ("indexer", "executor-door", False),
        ("backend", "meilisearch", True),
        ("caddy", "meilisearch", False),
        ("frontend", "meilisearch", False),
        ("executor", "meilisearch", False),
    ],
)
def test_only_the_backend_and_the_workers_can_find_the_database_valkey_and_meilisearch(service, host, expected):
    assert _resolves(service, host) is expected


def test_the_database_keeps_its_data_inside_the_db_data_volume():
    container = _compose("ps", "-q", "db").stdout.strip()
    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{json .Mounts}}", container], capture_output=True, text=True, timeout=30
    )
    mounts = [m for m in json.loads(inspected.stdout) if m["Type"] == "volume" and m["Name"].endswith("_db_data")]
    assert len(mounts) == 1, inspected.stdout
    mount = mounts[0]["Destination"]
    result = _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin", "-d", "megooitadmin", "-tAc", "SHOW data_directory",
    )
    assert result.returncode == 0, result.stderr
    data_directory = result.stdout.strip()
    assert data_directory == mount or data_directory.startswith(mount + "/"), (data_directory, mount)


def test_the_server_holds_only_the_api_roles_url():
    # Names and booleans only, so a failure never prints a password.
    variables = _environ_of("backend")
    names = set(variables)
    assert "DATABASE_OWNER_URL" not in names
    serves_as_api_role = variables.get("DATABASE_URL", "").startswith("postgresql+asyncpg://megooitadmin_api:")
    assert serves_as_api_role is True


def _psql_as_api_role(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_API_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_api", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_api_role_logs_in_and_may_not_update_audit_log():
    login = _psql_as_api_role("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_api"
    update = _psql_as_api_role("UPDATE audit_log SET reason = 'changed'")
    assert update.returncode != 0, update.stdout
    assert "permission denied" in update.stderr


def _psql_as_collector(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_COLLECTOR_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_collector", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_backend_sets_the_collector_password_and_does_not_hold_it():
    login = _psql_as_collector("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_collector"
    assert "DATABASE_COLLECTOR_URL" not in _environ_of("backend")


def _psql_as_logs_role(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_LOGS_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_logs", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_backend_sets_the_logs_password_and_does_not_hold_it():
    login = _psql_as_logs_role("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_logs"
    assert "DATABASE_LOGS_URL" not in _environ_of("backend")


def _psql_as_executor_role(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_EXECUTOR_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_executor", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_backend_sets_the_executor_password_and_does_not_hold_it():
    login = _psql_as_executor_role("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_executor"
    assert "DATABASE_EXECUTOR_URL" not in _environ_of("backend")


def _psql_as_gateway_role(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_GATEWAY_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_gateway", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_backend_sets_the_gateway_password_and_does_not_hold_it():
    login = _psql_as_gateway_role("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_gateway"
    assert "DATABASE_GATEWAY_URL" not in _environ_of("backend")


def _psql_as_agent_role(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_AGENT_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_agent", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_backend_sets_the_agent_password_and_does_not_hold_it():
    login = _psql_as_agent_role("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_agent"
    assert "DATABASE_AGENT_URL" not in _environ_of("backend")


def _psql_as_indexer_role(sql: str) -> subprocess.CompletedProcess[str]:
    return _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_INDEXER_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin_indexer", "-d", "megooitadmin", "-tAc", sql,
    )


def test_the_backend_sets_the_indexer_password_and_does_not_hold_it():
    login = _psql_as_indexer_role("SELECT current_user")
    assert login.returncode == 0, login.stderr
    assert login.stdout.strip() == "megooitadmin_indexer"
    assert "DATABASE_INDEXER_URL" not in _environ_of("backend")


def test_the_backend_holds_no_executor_token():
    assert "EXECUTOR_TOKEN" not in _environ_of("backend")


def test_only_the_executor_and_the_gateway_hold_the_executor_token():
    # Compared, never printed: the gateway asks the executor's door with the token the executor checks.
    for service in ("executor", "gateway"):
        assert (_environ_of(service).get("EXECUTOR_TOKEN") == _env("EXECUTOR_TOKEN")) is True, service
    assert _environ_of("gateway").get("EXECUTOR_URL") == "http://executor-door:8100"
    holders = {
        service for service, declared in _model()["services"].items()
        if "EXECUTOR_TOKEN" in (declared.get("environment") or {})
    }
    assert holders == {"executor", "gateway"}


EXECUTOR_DOOR_HEALTH = (
    "import urllib.request; "
    "print(urllib.request.urlopen('http://executor-door:8100/internal/health', timeout=3).status)"
)


def test_the_backend_cannot_reach_the_executor_door():
    # The alias lives on exec only, where the backend never is.
    assert _resolves("backend", "executor-door") is False
    assert _compose("exec", "-T", "backend", "python", "-c", EXECUTOR_DOOR_HEALTH).returncode != 0


@pytest.mark.parametrize("service", ["collector", "logs"])
def test_the_collector_and_the_logs_worker_cannot_reach_the_executor_door(service):
    # They share servers with the executor and find its name there, but the door listens on exec only.
    assert _resolves(service, "executor") is True
    assert _resolves(service, "executor-door") is False
    assert _connects(service, "executor", 8100) is False


def test_the_gateway_reaches_the_executor_door():
    result = _compose("exec", "-T", "gateway", "python", "-c", EXECUTOR_DOOR_HEALTH)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "200"


def test_the_backend_cannot_connect_to_the_executors_port():
    # The backend shares servers with the executor and finds its name there, but the door listens on exec only.
    assert _resolves("backend", "executor") is True
    probe = "import socket; socket.create_connection(('executor', 8100), timeout=3)"
    assert _compose("exec", "-T", "backend", "python", "-c", probe).returncode != 0


def _address_of(service: str, network: str) -> str:
    container = _compose("ps", "-q", service).stdout.strip()
    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container],
        capture_output=True, text=True, timeout=30,
    )
    assert inspected.returncode == 0, inspected.stderr
    address = json.loads(inspected.stdout)[f"{_env('MEGOO_SERVICES_PROJECT')}_{network}"]["IPAddress"]
    assert address, network
    return address


def _connects(service: str, host: str, port: int) -> bool:
    probe = f"import socket; socket.create_connection(({host!r}, {port}), timeout=3)"
    return _compose("exec", "-T", service, "python", "-c", probe).returncode == 0


def test_the_vault_door_answers_on_vault_and_not_on_servers_or_exec():
    assert _connects("backend", "vault-door", 8101) is True
    # The backend shares servers with the executor, but the vault door does not listen there.
    assert _connects("backend", _address_of("executor", "servers"), 8101) is False
    # Only the executor is on exec and vault both: on exec its own address does not answer on 8101.
    assert _connects("executor", _address_of("executor", "vault"), 8101) is True
    assert _connects("executor", _address_of("executor", "exec"), 8101) is False
    # The database shares exec with the executor and finds it there, but not the name it has on vault.
    assert _compose("exec", "-T", "db", "getent", "hosts", "executor").returncode == 0
    assert _compose("exec", "-T", "db", "getent", "hosts", "vault-door").returncode != 0


def test_the_gateway_answers_401_without_a_token_on_core_and_sandbox():
    probe = (
        "import sys, urllib.error, urllib.request\n"
        "for host in ('gateway-core', 'gateway-sandbox'):\n"
        "    request = urllib.request.Request(f'http://{host}:8200/mcp', data=b'{}', method='POST',\n"
        "                                     headers={'Content-Type': 'application/json'})\n"
        "    try:\n"
        "        status = urllib.request.urlopen(request, timeout=3).status\n"
        "    except urllib.error.HTTPError as error:\n"
        "        status = error.code\n"
        "    print(host, status)\n"
    )
    result = _compose("exec", "-T", "gateway", "python", "-c", probe)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["gateway-core 401", "gateway-sandbox 401"]


def test_nothing_answers_on_the_gateways_exec_vault_and_model_egress_addresses():
    # The gateway is on exec, vault and model_egress to reach out; it serves only on core and sandbox.
    assert _connects("gateway", _address_of("gateway", "core"), 8200) is True
    for network in ("exec", "vault", "model_egress"):
        assert _connects("gateway", _address_of("gateway", network), 8200) is False, network


def test_no_caller_holds_auth_secret_key():
    # Only an upgraded instance's .env still has it, for the backend's re-seal: a fresh stack passes it empty.
    # Tested outside the assert, so a failure never prints the backend's environment or a key.
    holds_a_key = bool(_environ_of("backend").get("AUTH_SECRET_KEY"))
    assert not holds_a_key
    for service in ("collector", "logs", "executor", "gateway", "agent", "indexer"):
        assert "AUTH_SECRET_KEY" not in _environ_of(service), service


def test_the_api_role_can_read_metrics_1m():
    result = _psql_as_api_role("SELECT count(*) FROM metrics_1m")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0"


def test_caddy_accepts_the_caddyfile_and_finds_nothing_to_reformat():
    validate = _compose("exec", "-T", "caddy", "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile")
    assert validate.returncode == 0, validate.stdout + validate.stderr
    # caddy fmt prints the file as it would format it; --diff prints every line too, so it cannot be empty.
    fmt = _compose("exec", "-T", "caddy", "caddy", "fmt", "/etc/caddy/Caddyfile")
    assert fmt.returncode == 0, fmt.stderr
    assert fmt.stdout == CADDYFILE.read_text()


@contextmanager
def _invited_client(
    owner: httpx.Client, name: str, email: str, grants: list[dict], platform_role: str | None = None
) -> Iterator[tuple[str, httpx.Client]]:
    """The Owner invites a person with these grants, or this platform role, who accepts, enrols an authenticator and
    is signed in.

    The password is "<name in lower case>'s own long password"."""
    invite = {"name": name, "email": email, "platform_role": platform_role, "grants": grants}
    response = owner.post("/api/users", json=invite)
    assert response.status_code == 200, response.text
    user_id, token = response.json()["user_id"], response.json()["token"]
    with httpx.Client(base_url=_env("STACK_URL"), timeout=10) as client:
        response = client.post("/api/auth/invite/check", json={"token": token})
        assert response.status_code == 200, response.text
        assert response.json() == {"name": name, "email": email}
        password = f"{name.lower()}'s own long password"
        response = client.post("/api/auth/invite/accept", json={"token": token, "password": password})
        assert response.status_code == 200, response.text
        response = client.post("/api/auth/mfa/enrol", json={})
        assert response.status_code == 200, response.text
        code = pyotp.TOTP(response.json()["secret"]).now()
        response = client.post("/api/auth/mfa/enrol/confirm", json={"code": code})
        assert response.status_code == 200, response.text
        yield user_id, client


def test_a_staging_only_admin_sees_only_staging_is_refused_settings_and_is_disabled(owner):
    # The design's walkthrough on the real stack: two groups, an Admin on staging only, then disabled.
    groups = {}
    for name in ("staging", "production"):
        response = owner.post("/api/server-groups", json={"name": name})
        assert response.status_code == 200, response.text
        groups[name] = response.json()["id"]
    grants = [{"group_id": groups["staging"], "role": "admin", "connect_ssh": True}]
    with _invited_client(owner, "Ada", "ada@stack.invalid", grants) as (ada_id, client):
        response = client.get("/api/auth/me")
        assert response.status_code == 200, response.text
        assert [(g["group_name"], g["role"]) for g in response.json()["grants"]] == [("staging", "admin")]
        response = client.get("/api/server-groups")
        assert response.status_code == 200, response.text
        assert [group["name"] for group in response.json()] == ["staging"]
        assert client.get("/api/users").status_code == 403
        assert client.get("/settings").status_code == 200

        server_ids = {}
        for name in ("staging", "production"):
            server = {"name": f"stack-{name}-01", "address": "10.0.0.1", "group_id": groups[name], "os": "linux", "port": 22}
            response = owner.post("/api/servers", json=server)
            assert response.status_code == 200, response.text
            server_ids[name] = response.json()["id"]
        response = client.get("/api/servers")
        assert response.status_code == 200, response.text
        assert [server["name"] for server in response.json()] == ["stack-staging-01"]
        assert client.get(f"/api/servers/{server_ids['production']}").status_code == 404

        response = owner.post(f"/api/users/{ada_id}/disable")
        assert response.status_code == 204, response.text
        assert client.get("/api/auth/me").status_code == 401
        response = client.post("/api/auth/login", json={"email": "ada@stack.invalid", "password": "ada's own long password"})
        assert (response.status_code, response.json()) == (401, {"detail": "invalid_credentials"})


def test_the_logs_page_answers_and_a_shared_view_reaches_another_reader(owner):
    assert owner.get("/logs").status_code == 200
    response = owner.post("/api/server-groups", json={"name": "logs-views"})
    assert response.status_code == 200, response.text
    group_id = response.json()["id"]
    server = {"name": "stack-logs-01", "address": "10.0.0.1", "group_id": group_id, "os": "linux", "port": 22}
    response = owner.post("/api/servers", json=server)
    assert response.status_code == 200, response.text
    view = {"name": "Stack view", "shared": True, "sources": [{"kind": "journal", "server_id": response.json()["id"]}]}
    response = owner.post("/api/log-views", json=view)
    assert response.status_code == 200, response.text

    grants = [{"group_id": group_id, "role": "operator", "view_logs": True}]
    with _invited_client(owner, "Olga", "olga@stack.invalid", grants) as (_, client):
        response = client.get("/api/log-views")
        assert response.status_code == 200, response.text
        assert [(v["name"], v["is_mine"], v["can_edit"]) for v in response.json()] == [("Stack view", False, False)]


def test_the_knowledge_base_redacts_and_queues_through_caddy(owner):
    # The task's done-when on the real stack: an Admin's entry is redacted through the vault door and verified; an
    # agent's entry waits in the review queue until the Admin verifies it.
    response = owner.post("/api/server-groups", json={"name": "kb-stack"})
    assert response.status_code == 200, response.text
    group_id = response.json()["id"]
    server = {"name": "stack-kb-01", "address": "10.0.0.1", "group_id": group_id, "os": "linux", "port": 22}
    response = owner.post("/api/servers", json=server)
    assert response.status_code == 200, response.text
    server_id = response.json()["id"]
    value = "kb-stack-" + secrets.token_hex(8)
    secret = {"name": "KB_STACK_KEY", "group_id": group_id, "type": "api_token", "value": value,
              "server_ids": [server_id]}
    response = owner.post("/api/secrets", json=secret)
    assert response.status_code == 201, response.text

    grants = [{"group_id": group_id, "role": "admin"}]
    with _invited_client(owner, "Kira", "kira@stack.invalid", grants) as (_, client):
        entry = {"group_id": group_id, "type": "runbook", "title": "Rotate the API token",
                 "body": f"Call the API with {value} as the token.", "server_ids": [server_id]}
        response = client.post("/api/kb/entries", json=entry)
        assert response.status_code == 201, response.text
        response = client.get(f"/api/kb/entries/{response.json()['id']}")
        assert response.status_code == 200, response.text
        written = response.json()
        assert "[REDACTED:KB_STACK_KEY]" in written["body"] and value not in written["body"]
        assert written["state"] == "verified"

        session_id, entry_id = uuid4(), uuid4()
        UUID(group_id)  # only a UUID goes into the SQL
        _owner_sql(
            "INSERT INTO agent_sessions (id, user_id, profile_name, backend, started_at) "
            f"SELECT '{session_id}', id, 'Stack KB agent', 'litellm', now() FROM users WHERE email = '{OWNER_EMAIL}'"
        )
        _owner_sql(
            "INSERT INTO kb_entries (id, server_group_id, type, title, current_version, state) "
            f"VALUES ('{entry_id}', '{group_id}', 'resolution', 'Freed disk space', 1, 'unreviewed')"
        )
        _owner_sql(
            "INSERT INTO kb_versions (entry_id, number, title, body, tags, servers, author_type, agent_session_id, "
            f"author_name) VALUES ('{entry_id}', 1, 'Freed disk space', 'Removed old logs.', '{{}}', '[]', 'agent', "
            f"'{session_id}', 'Stack KB agent')"
        )
        response = client.get("/api/kb/review")
        assert response.status_code == 200, response.text
        assert [e["id"] for e in response.json()["unreviewed"]] == [str(entry_id)]
        response = client.post(f"/api/kb/entries/{entry_id}/verify", json={"version": 1})
        assert response.status_code == 200, response.text
        response = client.get("/api/kb/review")
        assert response.status_code == 200, response.text
        assert str(entry_id) not in [e["id"] for e in response.json()["unreviewed"] + response.json()["stale"]]

        assert client.get("/knowledge-base").status_code == 200


def _owner_sql(sql: str) -> str:
    """What the SQL prints, read as the database owner: one line per row, columns split by |."""
    result = _compose(
        "exec", "-T", "-e", f"PGPASSWORD={_env('POSTGRES_PASSWORD')}", "db",
        "psql", "-h", "127.0.0.1", "-U", "megooitadmin", "-d", "megooitadmin", "-tA", "-F", "|", "-c", sql,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _audit_of_server(server_id: str) -> list[tuple[str, str]]:
    """(action, result) of each audit event of the server, oldest first, read as the database owner."""
    UUID(server_id)  # only a UUID goes into the SQL
    sql = f"SELECT action, result FROM audit_log WHERE target_type = 'server' AND target_id = '{server_id}' ORDER BY seq"
    return [tuple(line.split("|")) for line in _owner_sql(sql).splitlines() if line]


def test_the_owner_pins_and_tests_the_fake_server_and_a_swapped_key_is_refused(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "ssh-lab"}).json()["id"]
    server = {"name": "fake-server", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200
    result = owner.post(f"/api/servers/{server_id}/connection-test", timeout=30).json()
    assert result["ok"] is True, result
    assert [c["status"] for c in result["checks"]] == ["passed"] * 7 + ["not_run"], result
    assert _compose_with_fake_server("exec", "-T", "fake-server", "swap-host-key").returncode == 0
    refused = owner.post(f"/api/servers/{server_id}/connection-test", timeout=30).json()
    assert (refused["ok"], refused["reason"]) == (False, "host_key_changed")
    assert owner.get(f"/api/servers/{server_id}").json()["host_key_state"] == "changed"
    events = _audit_of_server(server_id)
    assert ("server.created", "success") in events
    assert ("server.connection_tested", "success") in events


def test_the_setup_script_downloads_through_caddy(owner):
    response = owner.get("/api/ssh/setup-script")
    assert response.status_code == 200, response.text
    assert response.text.startswith("#!/bin/sh")
    assert "megoo-setup.sh" in response.headers["content-disposition"]


def _wait(check: Callable[[], bool], timeout: float, what: str, every: float = 2) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            pytest.fail(f"Not within {timeout:.0f} s: {what}")
        time.sleep(every)


def _db_now() -> str:
    return _owner_sql("SELECT now()").strip()


def _newest(server_id: str) -> str:
    """The time of the server's newest sample, -infinity without one."""
    UUID(server_id)  # only a UUID goes into the SQL
    return _owner_sql(f"SELECT coalesce(max(time), '-infinity') FROM metrics WHERE server_id = '{server_id}'").strip()


def _newer(server_id: str, t: str) -> bool:
    """Whether the server has a sample newer than t, a time the database printed."""
    UUID(server_id)  # only a UUID goes into the SQL
    return _owner_sql(f"SELECT coalesce(max(time) > '{t}', false) FROM metrics WHERE server_id = '{server_id}'").strip() == "t"


def _monitoring(owner: httpx.Client, server_id: str) -> dict | None:
    return owner.get(f"/api/servers/{server_id}").json()["monitoring"]


def _state(owner: httpx.Client, server_id: str) -> str | None:
    monitoring = _monitoring(owner, server_id)
    return monitoring and monitoring["state"]


SUBSCRIBE_PROBE = """
import asyncio, sys, uuid
from app.core.valkey import valkey_client
from app.metrics.fanout import subscribe

async def main():
    client = valkey_client()
    async with subscribe(client, [uuid.UUID(sys.argv[1])]) as samples:
        await asyncio.wait_for(anext(samples), 20)
    await client.aclose()
    print("received")

asyncio.run(main())
"""


def test_the_collector_streams_the_fake_server_and_survives_restarts_and_a_network_drop(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "metrics-lab"}).json()["id"]
    server = {"name": "fake-server-metrics", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    # The collector finds the pinned server within one poll and streams it.
    _wait(lambda: _newest(server_id) != "-infinity", 60, "a sample of the fake server in metrics")
    _wait(lambda: _state(owner, server_id) == "reachable", 60, "the fake server is reachable")
    probe = _compose("exec", "-T", "backend", "python", "-c", SUBSCRIBE_PROBE, server_id)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "received"

    t = _db_now()
    assert _compose_with_fake_server("restart", "fake-server").returncode == 0
    _wait(lambda: _newer(server_id, t), 90, "a sample after the fake server restarted")

    t = _db_now()
    assert _compose("restart", "collector").returncode == 0
    _wait(lambda: _newer(server_id, t), 90, "a sample after the collector restarted")

    container = _compose_with_fake_server("ps", "-q", "fake-server").stdout.strip()
    assert container
    network = f"{_env('MEGOO_SERVICES_PROJECT')}_servers"
    disconnected = subprocess.run(["docker", "network", "disconnect", network, container], capture_output=True, text=True, timeout=60)
    assert disconnected.returncode == 0, disconnected.stderr
    try:
        _wait(lambda: _state(owner, server_id) == "unreachable", 90, "the fake server is unreachable without its network")
    finally:
        # Back on its network even when the wait failed, so the checks after this one find it.
        t = _db_now()
        connect = ["docker", "network", "connect", "--alias", "fake-server", network, container]
        reconnected = subprocess.run(connect, capture_output=True, text=True, timeout=60)
    assert reconnected.returncode == 0, reconnected.stderr
    _wait(lambda: _state(owner, server_id) == "reachable" and _newer(server_id, t), 150, "samples again once the network is back")


def _checks(owner: httpx.Client, server_id: str) -> dict:
    return owner.get(f"/api/servers/{server_id}/checks").json()


def test_the_collector_checks_the_fake_server_and_lists_its_containers(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "checks-lab"}).json()["id"]
    server = {"name": "fake-server-checks", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    # The first round starts soon after the stream and runs one check at a time.
    _wait(lambda: all(c["status"] == "ok" for c in _checks(owner, server_id)["checks"]), 120, "seven ok checks of the fake server")
    checks = _checks(owner, server_id)
    kinds = ["containers", "processes", "services", "logins", "updates", "certificates", "system"]
    assert [c["kind"] for c in checks["checks"]] == kinds
    assert checks["can_view_processes"] is True
    services = next(c for c in checks["checks"] if c["kind"] == "services")
    assert services["data"]["failed"] == 1

    containers = owner.get(f"/api/servers/{server_id}/containers").json()
    assert [(c["compose_project"], c["name"]) for c in containers] == [
        ("monitoring", "monitoring-grafana-1"),
        ("shop", "shop-db-1"),
        ("shop", "shop-web-1"),
        (None, "hello-adhoc"),
    ]


SEARCH_INDEX = """
import os, sys
import httpx
from app.search.keys import SEARCH, value

index, q = sys.argv[1:]
key = value(os.environ["MEILI_MASTER_KEY"], SEARCH)
answer = httpx.post(f"http://meilisearch:7700/indexes/{index}/search", json={"q": q, "matchingStrategy": "all"},
                    headers={"Authorization": f"Bearer {key}"}, timeout=5)
if answer.status_code != 200:
    sys.exit(f"The search answered {answer.status_code}")
print(*(hit["id"] for hit in answer.json()["hits"]), sep="\\n")
"""


def _found(index: str, q: str) -> list[str]:
    """The IDs a search of the index finds, asked in the backend's container with the key that may only search."""
    result = _compose("exec", "-T", "backend", "python", "-c", SEARCH_INDEX, index, q)
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


def _indexed_server(owner: httpx.Client, group_name: str, name: str) -> str:
    """A new server in a new group, once a search finds it."""
    response = owner.post("/api/server-groups", json={"name": group_name})
    assert response.status_code == 200, response.text
    server = {"name": name, "address": "10.0.0.1", "group_id": response.json()["id"], "os": "linux", "port": 22}
    response = owner.post("/api/servers", json=server)
    assert response.status_code == 200, response.text
    server_id = response.json()["id"]
    _wait(lambda: _found("servers", name) == [server_id], 30, f"{name} in the search index")
    return server_id


def _rename(owner: httpx.Client, server_id: str, name: str) -> None:
    response = owner.patch(f"/api/servers/{server_id}", json={"name": name})
    assert response.status_code == 200, response.text


def test_a_server_renamed_through_caddy_is_found_within_5_seconds(owner):
    server_id = _indexed_server(owner, "search-rename", "marigold")
    _rename(owner, server_id, "periwinkle")
    _wait(
        lambda: _found("servers", "periwinkle") == [server_id] and _found("servers", "marigold") == [],
        timeout=5, what="the server under its new name only", every=0.25,
    )


def _rebuilds_by_command() -> list[str]:
    """The result of each rebuild somebody asked for with make reindex, oldest first."""
    return _owner_sql(
        "SELECT result FROM audit_log WHERE action = 'search.reindexed' AND result_detail->>'asked_by' = 'cli' "
        "ORDER BY seq"
    ).split()


def test_make_reindex_succeeds(owner):
    server_id = _indexed_server(owner, "search-reindex", "chestnut")
    before = _rebuilds_by_command()
    result = _compose("exec", "-T", "backend", "python", "-m", "app.search.cli", "reindex")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines()[-1] == "Rebuilt 7 indexes."
    assert _found("servers", "chestnut") == [server_id]
    assert _rebuilds_by_command() == [*before, "success"]


def test_a_server_created_through_caddy_is_found_by_a_search(owner):
    server_id = _indexed_server(owner, "search-route", "hawthorn")
    response = owner.get("/api/search", params={"q": "hawthorn", "type": "server"})
    assert response.status_code == 200, response.text
    found = response.json()
    first = found["items"][0]
    assert (first["type"], first["id"]) == ("server", server_id)
    assert any(piece["match"] for piece in first["title"])
    assert found["counts"] == {"server": 1}


def test_the_indexer_stays_healthy_while_meilisearch_is_down(owner):
    server_id = _indexed_server(owner, "search-down", "tamarind")
    try:
        stopped = _compose("stop", "meilisearch")
        assert stopped.returncode == 0, stopped.stderr
        _rename(owner, server_id, "juniper")
        assert _get("/api/health").status_code == 200
        time.sleep(35)  # a heartbeat from before the stop is too old by now
        health = _compose("exec", "-T", "indexer", "python", "-m", "app.indexer.health")
        assert health.returncode == 0, health.stderr
        assert _get("/api/health").status_code == 200
    finally:
        # Running again even when a check failed, so the checks after this one find it.
        started = _compose("start", "meilisearch")
    assert started.returncode == 0, started.stderr
    _wait(lambda: _running("meilisearch")["State"]["Health"]["Status"] == "healthy", 60, "meilisearch is healthy again")
    # The indexer's tries are up to a minute apart after this long without an answer.
    _wait(
        lambda: _found("servers", "juniper") == [server_id] and _found("servers", "tamarind") == [],
        120, "the server under its new name only, once meilisearch is back",
    )


def test_no_container_log_holds_a_searched_word(owner):
    word = f"zebra{secrets.token_hex(8)}"
    # The Audit page keeps its search text in its own address, which the browser then sends as the Referer.
    referer = {"Referer": f"{_env('STACK_URL')}/audit?q={word}"}
    for path in ("/api/search", "/api/audit/events", "/api/kb/entries"):
        response = owner.get(path, params={"q": word}, headers=referer)
        assert response.status_code == 200, response.text
    try:
        stopped = _compose("stop", "backend")
        assert stopped.returncode == 0, stopped.stderr
        # Caddy logs a request only when it cannot pass it on.
        assert owner.get("/api/search", params={"q": word}, headers=referer).status_code == 502
    finally:
        # Running again even when a check failed, so the checks after this one find it.
        started = _compose("start", "backend")
    assert started.returncode == 0, started.stderr
    _wait(lambda: _running("backend")["State"]["Health"]["Status"] == "healthy", 120, "the backend is healthy again")
    logs = _container_logs()
    # Each test outside the assert: pytest would print the logs.
    leaked = word in logs
    assert not leaked, "a searched word in the containers' logs"
    by_backend, by_caddy = "q=[hidden]" in logs, "q=%5Bhidden%5D" in logs
    assert by_backend, "no line of the backend with the search text hidden"
    assert by_caddy, "no line of Caddy with the search text hidden"


READ_DECISION_STUB = """
import urllib.request
print(urllib.request.urlopen("http://127.0.0.1:8090/received", timeout=5).read().decode())
"""


def test_the_gateway_asks_the_decision_model_on_its_own_way_out(owner):
    # The stack's decision stub is on model_egress, which only the gateway joins. The key is a throwaway.
    key = "stack-model-key-not-a-secret-" + uuid4().hex
    settings = {"enabled": True, "model": "typesafe/jev-1.13", "api_base": "http://decision-stub:8090", "api_key": key}
    response = owner.put("/api/decision-model", json=settings)
    assert response.status_code == 200, response.text
    # The gateway opens the key through the vault door with its own token, then asks the stub.
    result = _compose_with_fake_server("exec", "-T", "gateway", "python", "-m", "app.gateway.decision_check")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.startswith("ok "), result.stdout
    assert key not in result.stdout + result.stderr
    received = _compose_with_fake_server("exec", "-T", "decision-stub", "python", "-c", READ_DECISION_STUB)
    assert received.returncode == 0, received.stderr
    requests = json.loads(received.stdout)
    # Compared, never printed.
    assert (requests[-1]["authorization"] == f"Bearer {key}") is True
    assert requests[-1]["body"]["state"] == "df -h"


@pytest.mark.parametrize(
    "address", [("decision-stub", 8090), ("embedding-stub", 8092), ("1.1.1.1", 443)],
    ids=["decision_stub", "embedding_stub", "internet"],
)
def test_a_container_on_sandbox_reaches_neither_the_decision_model_nor_the_internet(address):
    probe = f"import socket; socket.create_connection({address!r}, timeout=3)"
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--network", f"{_env('MEGOO_SERVICES_PROJECT')}_sandbox", "python:3.13-slim",
            "python", "-c", probe,
        ],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode != 0, result.stdout
    # The probe ran and failed to connect: not a missing image or network.
    assert "Traceback" in result.stderr and "docker:" not in result.stderr, result.stderr


FILL = "/var/tmp/megoo-fill"
READ_SINK = """
import urllib.request
print(urllib.request.urlopen("http://sink:8080/received", timeout=5).read().decode())
"""


def _received() -> dict:
    """What the sink has received: {"webhooks": [...], "mail": [...]}, read from inside the backend."""
    result = _compose_with_fake_server("exec", "-T", "backend", "python", "-c", READ_SINK)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _hooks_of(alert_id: str) -> list[str]:
    """The event of each generic JSON webhook of the alert, in the order the sink got them."""
    bodies = [json.loads(hook["body"]) for hook in _received()["webhooks"] if hook["path"] == "/hook"]
    return [body["event"] for body in bodies if body["alert"]["id"] == alert_id]


def _mail_about(headline: str) -> list[str]:
    return [mail["data"] for mail in _received()["mail"] if headline in mail["data"]]


def _root_alerts(owner: httpx.Client, server_id: str, rule_id: str) -> list[dict]:
    """The rule's alerts of the server's /. The fake server's bind mounts (/etc/hosts…) share the host's disk with its
    overlay /, so they fire too, each with its own alert and messages."""
    alerts = owner.get(f"/api/servers/{server_id}/alerts").json()
    return [alert for alert in alerts if alert["rule_id"] == rule_id and alert["instance"] == "/"]


def test_a_staged_disk_fill_fires_notifies_and_resolves(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "alerts-lab"}).json()["id"]
    server = {"name": "fake-server-alerts", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    email = {"enabled": True, "host": "sink", "port": 2525, "security": "none", "from_address": "alerts@example.com"}
    response = owner.put("/api/notifications/email", json=email)
    assert response.status_code == 200, response.text
    hook = {"name": "Sink", "kind": "webhook_json", "url": "http://sink:8080/hook"}
    response = owner.post("/api/notification-channels", json=hook)
    assert response.status_code == 200, response.text

    # The fake server's / is the overlay of its container: the threshold sits 128 MiB above what it uses now, and the
    # 256 MiB file crosses it.
    df = _compose_with_fake_server("exec", "-T", "fake-server", "df", "-kP", "/")
    assert df.returncode == 0, df.stderr
    used, avail = (int(field) for field in df.stdout.splitlines()[1].split()[2:4])
    threshold = (used + 131072) / (used + avail) * 100
    rule = {
        "name": "Staged disk fill", "metric": "disk.used_percent", "comparison": "above", "threshold": threshold,
        "duration_seconds": 0, "severity": "critical", "server_id": server_id,
    }
    response = owner.post("/api/alert-rules", json=rule)
    assert response.status_code == 200, response.text
    rule_id = response.json()["id"]

    try:
        filled = _compose_with_fake_server("exec", "-T", "fake-server", "fallocate", "-l", "256M", FILL)
        if filled.returncode != 0:
            dd = ["dd", "if=/dev/zero", f"of={FILL}", "bs=1M", "count=256"]
            filled = _compose_with_fake_server("exec", "-T", "fake-server", *dd)
        assert filled.returncode == 0, filled.stderr

        _wait(lambda: [a["state"] for a in _root_alerts(owner, server_id, rule_id)] == ["firing"], 90, "a firing alert of /")
        (alert,) = _root_alerts(owner, server_id, rule_id)
        headline = f"{server['name']}: / is "
        _wait(lambda: _hooks_of(alert["id"]) == ["fired"], 90, "the webhook of the fired alert at the sink")
        _wait(lambda: len(_mail_about(headline)) == 1, 90, "the mail of the fired alert at the sink")

        removed = _compose_with_fake_server("exec", "-T", "fake-server", "rm", "-f", FILL)
        assert removed.returncode == 0, removed.stderr
        _wait(lambda: [a["state"] for a in _root_alerts(owner, server_id, rule_id)] == ["resolved"], 90, "the resolved alert")
        _wait(lambda: _hooks_of(alert["id"]) == ["fired", "resolved"], 90, "the webhook of the resolved alert at the sink")
        _wait(lambda: len(_mail_about(headline)) == 2, 90, "the mail of the resolved alert at the sink")
        assert f"Resolved: {headline}" in _mail_about(headline)[1]
    finally:
        _compose_with_fake_server("exec", "-T", "fake-server", "rm", "-f", FILL)


def _socket_url() -> str:
    return _env("STACK_URL").replace("http", "ws", 1) + "/api/ws/metrics"


def test_ten_servers_stream_live_through_caddy(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "fleet"}).json()["id"]
    ids = []
    for n in range(1, 11):
        server = {"name": f"fleet-{n:02}", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
        server_id = owner.post("/api/servers", json=server).json()["id"]
        fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
        assert fetched["ok"], fetched
        pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
        assert pinned.status_code == 200, pinned.text
        ids.append(server_id)
    _wait(lambda: all(_state(owner, id_) == "reachable" for id_ in ids), 180, "ten fleet servers reachable")

    origin = Origin(_env("STACK_URL"))
    cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
    with connect(_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
        socket.send(json.dumps({"type": "subscribe", "view": "overview", "server_ids": ids}))
        assert json.loads(socket.recv(timeout=10)) == {"type": "subscribed", "server_ids": sorted(ids), "denied": []}
        waiting = set(ids)
        deadline = time.monotonic() + 60
        while waiting:
            left = deadline - time.monotonic()
            if left <= 0:
                pytest.fail(f"No overview within 60 s from {len(waiting)} of the ten servers")
            message = json.loads(socket.recv(timeout=left))
            assert message["type"] == "overview", message
            assert message["time"] is not None, message
            waiting.discard(message["server_id"])

    with pytest.raises(InvalidStatus) as refused:
        connect(_socket_url(), origin=Origin("http://evil.example"), additional_headers=cookie, open_timeout=10)
    assert refused.value.response.status_code == 403

    with connect(_socket_url(), origin=origin, open_timeout=10) as socket:
        with pytest.raises(ConnectionClosed) as closed:
            socket.recv(timeout=10)
    assert closed.value.rcvd.code == 4401


def _logs_socket_url() -> str:
    return _env("STACK_URL").replace("http", "ws", 1) + "/api/ws/logs"


def _tails_on_fake_server() -> int:
    """How many tail -F run on the fake server. pgrep -c prints 0 (and exits 1) when none does."""
    return int(_compose_with_fake_server("exec", "-T", "fake-server", "pgrep", "-c", "-f", "^tail .*-F").stdout.strip())


APPEND = 'mkdir -p "$(dirname "$1")" && p=$1 && shift && printf "%s\\n" "$@" >> "$p"'


def _append_on_fake_server(path: str, *lines: str) -> None:
    written = _compose_with_fake_server("exec", "-T", "fake-server", "sh", "-c", APPEND, "sh", path, *lines)
    assert written.returncode == 0, written.stderr


def _lines_from(socket, count: int, timeout: float = 30) -> list[tuple[int, str]]:
    """(seq, text) of the next count lines the logs socket sends, which sends nothing else meanwhile."""
    received: list[tuple[int, str]] = []
    deadline = time.monotonic() + timeout
    while len(received) < count:
        left = deadline - time.monotonic()
        if left <= 0:
            pytest.fail(f"Not within {timeout:.0f} s: {count} lines, got {received}")
        message = json.loads(socket.recv(timeout=left))
        assert message["type"] == "lines", message
        received += [(line["seq"], line["text"]) for line in message["lines"]]
    return received


def test_two_sockets_through_caddy_share_one_follower_of_a_file(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    # A new group gets the four starter patterns, /var/log/nginx/*.log among them.
    group = owner.post("/api/server-groups", json={"name": "logs-stack"}).json()["id"]
    server = {"name": "fake-server-logs", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    path = f"/var/log/nginx/stack-{uuid4().hex[:8]}.log"
    _append_on_fake_server(path, "one", "two", "three")

    origin = Origin(_env("STACK_URL"))
    cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
    subscribe = {"type": "subscribe", "sources": [{"kind": "file", "server_id": server_id, "path": path}]}
    with (
        connect(_logs_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as first,
        connect(_logs_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as second,
    ):
        for socket in (first, second):
            socket.send(json.dumps(subscribe))
            subscribed = json.loads(socket.recv(timeout=30))
            assert (subscribed["type"], len(subscribed["sources"]), subscribed["denied"]) == ("subscribed", 1, []), subscribed
            backlog = json.loads(socket.recv(timeout=10))
            assert (backlog["type"], backlog.get("backlog")) == ("lines", True), backlog
            # The first viewer may ask before tail printed the file's last lines: then they follow the empty backlog.
            seen = [(line["seq"], line["text"]) for line in backlog["lines"]]
            assert seen + _lines_from(socket, 3 - len(seen)) == [(1, "one"), (2, "two"), (3, "three")]

        _append_on_fake_server(path, "four", "five")
        for socket in (first, second):
            assert _lines_from(socket, 2) == [(4, "four"), (5, "five")]

        assert _tails_on_fake_server() == 1

    # 5 s of grace after the last viewer, then the worker closes the channel and the wrapper ends tail.
    _wait(lambda: _tails_on_fake_server() == 0, 30, "no tail -F on the fake server once both sockets closed")


def test_the_dialog_lists_the_services_and_a_matching_file_through_caddy(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    # A new group gets the four starter patterns, /var/log/nginx/*.log among them.
    group = owner.post("/api/server-groups", json={"name": "logs-listing-stack"}).json()["id"]
    server = {"name": "fake-server-listing", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    path = f"/var/log/nginx/listing-{uuid4().hex[:8]}.log"
    _append_on_fake_server(path, "one")

    units = owner.get(f"/api/servers/{server_id}/log-units", timeout=40).json()
    assert units["status"] == "ok", units
    names = [unit["unit"] for unit in units["units"]]
    assert names == ["cron.service", "nginx.service", "ssh.service", "systemd-tmpfiles-clean.service"], units
    assert next(unit for unit in units["units"] if unit["unit"] == "nginx.service")["state"] == "failed"

    files = owner.get(f"/api/servers/{server_id}/log-files", timeout=40).json()
    assert files["status"] == "ok", files
    assert path in files["files"], files
    assert all(file.startswith("/var/log/") for file in files["files"]), files


def _processes_socket_url() -> str:
    return _env("STACK_URL").replace("http", "ws", 1) + "/api/ws/processes"


def test_a_live_labelled_process_table_through_caddy(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "processes-stack"}).json()["id"]
    server = {"name": "fake-server-processes", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    # With cgroup: host every process of the fake server sits in its container's scope, docker-<id>.scope. Its own
    # docker lists made-up containers only, so the label is the first 12 characters of the id.
    container = _compose_with_fake_server("ps", "-q", "fake-server")
    assert container.returncode == 0, container.stderr
    label = {"kind": "container", "name": container.stdout.strip()[:12]}

    origin = Origin(_env("STACK_URL"))
    cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
    with connect(_processes_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
        socket.send(json.dumps({"type": "watch", "server_id": server_id}))
        watching = json.loads(socket.recv(timeout=30))
        assert watching["type"] == "watching", watching
        assert watching["server_id"] == server_id
        first = next(row for row in watching["processes"] if row["pid"] == 1)
        assert (first["name"], first["protected"]) == ("sshd", "pid_1"), first
        assert all(row["label"] == label for row in watching["processes"]), [
            (row["pid"], row["name"], row["cgroup"], row["label"]) for row in watching["processes"]
        ]

        changes = json.loads(socket.recv(timeout=10))
        assert changes["type"] == "changes", changes


def test_the_owner_ends_a_runaway_process_through_caddy(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "process-actions-stack"}).json()["id"]
    server = {"name": "fake-server-actions", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200

    # A runaway process: a busy loop of its own session, as root.
    loop = "setsid sh -c 'while :; do :; done' > /dev/null 2>&1 < /dev/null & echo $!"
    started = _compose_with_fake_server("exec", "-T", "fake-server", "sh", "-c", loop)
    assert started.returncode == 0, started.stderr
    pid = int(started.stdout.strip())
    try:
        origin = Origin(_env("STACK_URL"))
        cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
        with connect(_processes_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
            socket.send(json.dumps({"type": "watch", "server_id": server_id}))
            watching = json.loads(socket.recv(timeout=30))
            assert watching["type"] == "watching", watching
            # The start time as the browser has it, from the row.
            row = next(row for row in watching["processes"] if row["pid"] == pid)
            first = next(row for row in watching["processes"] if row["pid"] == 1)

            refused = owner.post(f"/api/servers/{server_id}/processes/1/signal",
                                 json={"start": first["start"], "signal": "TERM", "reason": "Not PID 1"}, timeout=30)
            assert (refused.status_code, refused.json()) == (409, {"detail": "protected"})

            ended = owner.post(f"/api/servers/{server_id}/processes/{pid}/signal",
                               json={"start": row["start"], "signal": "TERM", "reason": "Runaway loop"}, timeout=30)
            assert ended.status_code == 200, ended.text
            assert (ended.json()["name"], ended.json()["pid"]) == ("sh", pid)

            deadline = time.monotonic() + 15
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    pytest.fail(f"PID {pid} not gone from the table within 15 s")
                message = json.loads(socket.recv(timeout=left))
                if message["type"] == "changes" and {"pid": pid, "start": row["start"]} in message["gone"]:
                    break

        stat = _compose_with_fake_server("exec", "-T", "fake-server", "ps", "-o", "stat=", "-p", str(pid))
        assert stat.stdout.strip() == "" or stat.stdout.strip().startswith("Z"), stat.stdout
        audit = _audit_of_server(server_id)
        assert ("processes.signal_sent", "success") in audit, audit
        assert ("processes.signal_sent", "failure") in audit, audit
    finally:
        _compose_with_fake_server("exec", "-T", "fake-server", "kill", "-KILL", str(pid))


def test_the_owner_restarts_a_container_through_caddy(owner):
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "workload-actions-stack"}).json()["id"]
    server = {"name": "fake-server-workloads", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    assert owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]}).status_code == 200
    cleared = _compose_with_fake_server("exec", "-T", "fake-server", "truncate", "-s", "0", "/var/log/fake-tools.log")
    assert cleared.returncode == 0, cleared.stderr

    # The image's docker_ps fixture holds a container whose ID is 64 ones.
    container_id = "1" * 64
    listed = owner.get(f"/api/servers/{server_id}/containers/live", timeout=30)
    assert listed.status_code == 200, listed.text
    assert listed.json()["status"] == "ok", listed.json()
    assert container_id in [row["container_id"] for row in listed.json()["containers"]], listed.json()

    restarted = owner.post(f"/api/servers/{server_id}/containers/{container_id}/actions",
                           json={"verb": "restart", "reason": "Stack check"}, timeout=90)
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()["verb"] == "restart", restarted.json()

    unit = owner.post(f"/api/servers/{server_id}/units/cron.service/actions",
                      json={"verb": "restart", "reason": "Stack check"}, timeout=90)
    assert unit.status_code == 200, unit.text

    log = _compose_with_fake_server("exec", "-T", "fake-server", "cat", "/var/log/fake-tools.log").stdout
    assert f"docker [restart] [{container_id}]" in log, log
    assert "systemctl [--no-pager] [--no-ask-password] [restart] [--] [cron.service]" in log, log
    audit = _audit_of_server(server_id)
    assert ("containers.action_sent", "success") in audit, audit
    assert ("units.action_sent", "success") in audit, audit


def _terminal_socket_url() -> str:
    return _env("STACK_URL").replace("http", "ws", 1) + "/api/ws/terminal"


def _output_until(socket, text: str, timeout: float = 20) -> str:
    """What the terminal printed, read until it holds text. The socket sends only binary output meanwhile."""
    printed = ""
    deadline = time.monotonic() + timeout
    while text not in printed:
        left = deadline - time.monotonic()
        if left <= 0:
            pytest.fail(f"Not within {timeout:.0f} s: {text!r} in the terminal, got {printed!r}")
        message = socket.recv(timeout=left)
        assert isinstance(message, bytes), message
        printed += message.decode(errors="replace")
    return printed


def _ended_from(socket, timeout: float = 20) -> dict:
    """The ended message of the terminal, after whatever output and other messages (active, watchers) come before
    it."""
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            pytest.fail(f"No ended message within {timeout:.0f} s")
        message = socket.recv(timeout=left)
        if isinstance(message, str) and (parsed := json.loads(message))["type"] == "ended":
            return parsed


def _terminal_lab(owner: httpx.Client, group_name: str) -> str:
    """The fake server in a group of its own, pinned, that terminals open on as ops. Returns its id."""
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    # It prepares ops too, the plain account terminals sign in as.
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": group_name}).json()["id"]
    server = {"name": f"fake-{group_name}", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    # Its own pin: the key it fetches is the one the fake server holds now, after the swap test.
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
    assert pinned.status_code == 200, pinned.text
    settings = {"connection_settings": {"username": "megoo", "terminal_accounts": ["ops"]}}
    patched = owner.patch(f"/api/servers/{server_id}", json=settings)
    assert patched.status_code == 200, patched.text
    assert owner.get(f"/api/servers/{server_id}/terminal-access").json()["accounts"] == ["ops"]
    return server_id


@contextmanager
def _open_terminal(owner: httpx.Client, server_id: str) -> Iterator[tuple]:
    """A terminal socket on the server as ops, and its opened message."""
    origin = Origin(_env("STACK_URL"))
    cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
    request = {"type": "open", "server_id": server_id, "account": "ops", "reason": "stack test", "cols": 80, "rows": 24}
    with connect(_terminal_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
        socket.send(json.dumps(request))
        assert json.loads(socket.recv(timeout=10)) == {"type": "accepted"}
        opened = json.loads(socket.recv(timeout=30))
        assert opened["type"] == "opened", opened
        yield socket, opened


def test_the_owner_opens_a_terminal_on_the_fake_server_and_it_is_audited(owner):
    server_id = _terminal_lab(owner, "terminal-lab")
    with _open_terminal(owner, server_id) as (socket, opened):
        socket.send(b"whoami\n")
        # Neither the echoed command nor the prompt (ops@host) holds ops at the end of a line.
        _output_until(socket, "ops\r\n")
        socket.send(b"exit\n")
        ended = _ended_from(socket)
    assert (ended["type"], ended["reason"]) == ("ended", "exited"), ended

    def audited() -> bool:
        events = _audit_of_server(server_id)
        return ("remote_session.opened", "success") in events and ("remote_session.closed", "success") in events

    _wait(audited, 20, "remote_session.opened and remote_session.closed of the fake terminal")
    UUID(opened["session_id"])  # only a UUID goes into the SQL
    row = _owner_sql(f"SELECT account, end_reason FROM remote_sessions WHERE id = '{opened['session_id']}'")
    assert row.strip() == "ops|exited"


def test_the_owner_replays_a_recorded_terminal_and_ends_another(owner):
    server_id = _terminal_lab(owner, "recording-lab")
    with _open_terminal(owner, server_id) as (socket, opened):
        # The echoed command holds rec-$((20+3)), so only the shell's output holds rec-23.
        socket.send(b"echo rec-$((20+3))\n")
        _output_until(socket, "rec-23")
        socket.send(b"exit\n")
        ended = _ended_from(socket)
    assert (ended["type"], ended["reason"]) == ("ended", "exited"), ended
    sid = opened["session_id"]

    def recorded() -> bool:
        items = owner.get("/api/remote-sessions").json()["items"]
        return any(item["id"] == sid and item["recording_state"] == "available" for item in items)

    _wait(recorded, 20, "the recorded terminal listed with its recording available")
    replay = owner.get(f"/api/remote-sessions/{sid}/recording")
    assert replay.status_code == 200, replay.text
    assert replay.headers["cache-control"] == "no-store"
    assert replay.content.startswith(b"MRC1")
    assert b"rec-23" in replay.content
    _wait(
        lambda: ("remote_session.recording_played", "success") in _audit_of_server(server_id),
        20,
        "remote_session.recording_played of the recorded terminal",
    )

    with _open_terminal(owner, server_id) as (socket, opened):
        sid2 = opened["session_id"]
        response = owner.post(f"/api/remote-sessions/{sid2}/terminate", json={"reason": "stack test"})
        assert response.status_code == 200, response.text
        assert response.json() == {"closed": True}
        ended = _ended_from(socket)
    assert (ended["type"], ended["reason"], ended["note"]) == ("ended", "terminated", "stack test"), ended
    UUID(sid2)  # only a UUID goes into the SQL
    assert _owner_sql(f"SELECT end_reason FROM remote_sessions WHERE id = '{sid2}'").strip() == "terminated"


def test_the_owner_moves_files_over_sftp_through_caddy(owner):
    server_id = _terminal_lab(owner, "files-lab")
    group_id = owner.get(f"/api/servers/{server_id}").json()["group_id"]
    group = next(group for group in owner.get("/api/server-groups").json() if group["id"] == group_id)
    policy = group["session_policy"] | {"file_transfer": True}
    response = owner.put(f"/api/server-groups/{group_id}/session-policy", json=policy)
    assert response.status_code == 200, response.text

    data = os.urandom(2_000_000)
    local = hashlib.sha256(data).hexdigest()
    with _open_terminal(owner, server_id) as (socket, opened):
        assert opened["file_transfer"] is True
        sid = opened["session_id"]
        base = f"/api/remote-sessions/{sid}/files"
        home = owner.get(base).json()["path"]
        assert home == "/home/ops"

        # Through Caddy both ways: a body of 2 MB up, and the same bytes streamed back.
        uploaded = owner.put(f"{base}/content", params={"path": f"{home}/stack.bin"}, content=data, timeout=60)
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["sha256"] == local
        checked = owner.get(f"{base}/check", params={"path": f"{home}/stack.bin"})
        assert checked.status_code == 200, checked.text
        assert checked.json()["size"] == len(data)
        downloaded = owner.get(f"{base}/content", params={"path": f"{home}/stack.bin"}, timeout=60)
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == data

        text = owner.put(f"{base}/content", params={"path": f"{home}/stack.txt"}, content=b"one\n")
        assert text.status_code == 200, text.text
        opened_text = owner.get(f"{base}/text", params={"path": f"{home}/stack.txt"})
        assert opened_text.status_code == 200, opened_text.text
        assert opened_text.json()["content"] == "one\n"
        save = {"path": f"{home}/stack.txt", "content": "two\n", "expected_sha256": opened_text.json()["sha256"]}
        saved = owner.put(f"{base}/text", json=save)
        assert saved.status_code == 200, saved.text
        assert saved.json()["sha256"] == hashlib.sha256(b"two\n").hexdigest()

        renamed = owner.post(f"{base}/rename", json={"path": f"{home}/stack.bin", "new_path": f"{home}/stack2.bin"})
        assert renamed.status_code == 200, renamed.text
        for name in ("stack2.bin", "stack.txt"):
            deleted = owner.post(f"{base}/delete", json={"path": f"{home}/{name}"})
            assert deleted.status_code == 200, deleted.text

        found: list[dict] = []

        def recorded() -> bool:
            found[:] = owner.get(f"/api/remote-sessions/{sid}/file-actions").json()["items"]
            return len(found) >= 8

        _wait(recorded, 20, "the eight file actions of the session")
        assert sorted(item["action"] for item in found) == sorted([
            "sftp.uploaded", "sftp.downloaded", "sftp.uploaded", "sftp.downloaded",
            "sftp.edited", "sftp.renamed", "sftp.deleted", "sftp.deleted",
        ])
        for item in found:
            assert item["result"] == "success", item
            assert re.fullmatch(r"[0-9a-f]{64}", item["sha256"] or ""), item
        of_bin = {(item["action"], item["via"]) for item in found if item["path"] == f"{home}/stack.bin"}
        assert of_bin == {("sftp.uploaded", None), ("sftp.downloaded", None), ("sftp.renamed", None)}
        binary = (f"{home}/stack.bin", f"{home}/stack2.bin")
        assert all(item["sha256"] == local for item in found if item["path"] in binary)
        assert ("sftp.downloaded", "editor") in {(item["action"], item["via"]) for item in found}

        socket.send(b"exit\n")
        ended = _ended_from(socket)
    assert (ended["type"], ended["reason"]) == ("ended", "exited"), ended


def _desktop_socket_url() -> str:
    return _env("STACK_URL").replace("http", "ws", 1) + "/api/ws/desktop"


# The fake desktop's throwaway passwords (tools/fake-desktop/entrypoint.sh): desk's over RDP, and VNC's.
DESKTOP_PASSWORD = "desk-password-1"
VNC_PASSWORD = "vnc-pass"


def _desktop_lab(owner: httpx.Client, group_name: str, name: str, protocol: str) -> tuple[str, str]:
    """The fake desktop as a server in a group of its own, with the account a desktop signs in as: for rdp a Windows
    server at its RDP port, its certificate fetched and pinned, and desk; for vnc a Linux server with its VNC port,
    and the VNC password. Returns the server's id and the account's."""
    group = owner.post("/api/server-groups", json={"name": group_name}).json()["id"]
    if protocol == "rdp":
        server = {"name": name, "address": "fake-desktop", "group_id": group, "os": "windows", "port": 3389}
        account = {"username": "desk", "password": DESKTOP_PASSWORD}
    else:
        server = {
            "name": name, "address": "fake-desktop", "group_id": group, "os": "linux", "port": 22,
            "connection_settings": {"vnc_port": 5900},
        }
        account = {"password": VNC_PASSWORD}
    response = owner.post("/api/servers", json=server)
    assert response.status_code == 200, response.text
    server_id = response.json()["id"]
    if protocol == "rdp":
        fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
        assert (fetched["ok"], fetched["type"]) == (True, "x509"), fetched
        pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
        assert pinned.status_code == 200, pinned.text
        assert pinned.json()["host_key_state"] == "pinned", pinned.json()
    added = owner.post(f"/api/servers/{server_id}/desktop-accounts", json=account)
    assert added.status_code == 201, added.text
    return server_id, added.json()["id"]


@contextmanager
def _open_desktop(owner: httpx.Client, server_id: str, account_id: str, protocol: str) -> Iterator[tuple]:
    """A desktop socket on the server as the account, at 1024 by 768 and 96 DPI, and its opened message."""
    origin = Origin(_env("STACK_URL"))
    cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
    request = {
        "type": "open", "server_id": server_id, "account_id": account_id, "reason": "stack test",
        "width": 1024, "height": 768, "dpi": 96,
    }
    with connect(_desktop_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
        socket.send(json.dumps(request))
        assert json.loads(socket.recv(timeout=10)) == {"type": "accepted"}
        # guacd signs in and the backend waits for the remote screen's first frame, at most 30 s.
        opened = json.loads(socket.recv(timeout=40))
        assert (opened["type"], opened["protocol"]) == ("opened", protocol), opened
        yield socket, opened


def _instructions_until_sync(socket, timeout: float = 30) -> bytes:
    """guacd's instructions the socket sends, read until they hold a sync. Text messages (watchers, active) may come
    between the binary frames."""
    received = b""
    deadline = time.monotonic() + timeout
    while b"4.sync," not in received:
        left = deadline - time.monotonic()
        if left <= 0:
            pytest.fail(f"Not within {timeout:.0f} s: a sync from the desktop, after {len(received)} bytes")
        message = socket.recv(timeout=left)
        if isinstance(message, bytes):
            received += message
    return received


def _mouse(x: int, y: int, buttons: int) -> bytes:
    args = (str(x), str(y), str(buttons))
    return ("5.mouse," + ",".join(f"{len(arg)}.{arg}" for arg in args) + ";").encode()


def test_the_owner_works_a_desktop_replays_it_and_ends_another_through_caddy(owner):
    server_id, account_id = _desktop_lab(owner, "desktop-lab", "desk-1", "rdp")
    with _open_desktop(owner, server_id, account_id, "rdp") as (socket, opened):
        _instructions_until_sync(socket)
        for x, y, buttons in ((100, 100, 0), (200, 150, 0), (200, 150, 1), (200, 150, 0)):
            socket.send(_mouse(x, y, buttons))
    sid = opened["session_id"]

    found: list[dict] = []

    def recorded() -> bool:
        items = owner.get("/api/remote-sessions", params={"type": "desktop"}).json()["items"]
        found[:] = [item for item in items if item["id"] == sid]
        return bool(found) and found[0]["ended_at"] is not None and found[0]["recording_state"] == "available"

    _wait(recorded, 20, "the desktop listed as ended with its recording available")
    assert (found[0]["protocol"], found[0]["account"], found[0]["end_reason"]) == ("rdp", "desk", "disconnected")
    replay = owner.get(f"/api/remote-sessions/{sid}/recording", timeout=30)
    assert replay.status_code == 200, replay.text
    assert replay.headers["x-recording-format"] == "guacamole"
    assert replay.content.endswith(b"9.megoo-end;")
    assert b"4.sync," in replay.content
    assert _mouse(200, 150, 1) in replay.content

    with _open_desktop(owner, server_id, account_id, "rdp") as (socket, opened):
        sid2 = opened["session_id"]
        response = owner.post(f"/api/remote-sessions/{sid2}/terminate", json={"reason": "stack test"})
        assert response.status_code == 200, response.text
        assert response.json() == {"closed": True}
        ended = _ended_from(socket)
    assert (ended["type"], ended["reason"], ended["note"]) == ("ended", "terminated", "stack test"), ended
    UUID(sid2)  # only a UUID goes into the SQL
    assert _owner_sql(f"SELECT end_reason FROM remote_sessions WHERE id = '{sid2}'").strip() == "terminated"

    vnc_id, vnc_account = _desktop_lab(owner, "desktop-vnc-lab", "desk-vnc", "vnc")
    with _open_desktop(owner, vnc_id, vnc_account, "vnc") as (socket, opened):
        _instructions_until_sync(socket)


# The platform key's private half, opened by the executor's own vault door with the backend's token: only the test
# reads what it prints, and never prints it.
OPEN_SSH_KEY = """
import json, os, urllib.request
request = urllib.request.Request(
    "http://vault-door:8101/internal/openings/ssh-key", data=b"", method="POST",
    headers={"Authorization": "Bearer " + os.environ["VAULT_TOKEN_BACKEND"]},
)
with urllib.request.urlopen(request, timeout=10) as answer:
    print(json.load(answer)["private_key"])
"""


def _forms(value: bytes) -> list[str]:
    """forms() of tests/security/test_secret_leak.py, which this file cannot import: it loads the app's settings, and
    the stack run has no database URL."""
    return [
        value.decode(),
        base64.b64encode(value).decode(),
        base64.urlsafe_b64encode(value).decode(),
        value.hex(),
        value.hex().upper(),
        urllib.parse.quote(value, safe=""),
        json.dumps(value.decode())[1:-1],
    ]


def _agent_session(owner: httpx.Client, session_id: str) -> dict:
    response = owner.get(f"/api/agent-sessions/{session_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _said_rows(client: httpx.Client, session_id: str) -> list[dict]:
    """The session's messages without the rows that say what the knowledge base gave the agent: those depend on the
    entries the stack holds by then."""
    rows = _agent_session(client, session_id)["messages"]
    return [row for row in rows if row["role"] != "system" or row["content"]["event"] != "knowledge_given"]


def _proposals_of(owner: httpx.Client, session_id: str) -> list[dict]:
    response = owner.get("/api/proposals", params={"agent_session_id": session_id})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_an_agent_session_lists_the_servers_and_runs_an_approved_command_on_the_fake_server(owner):
    # The done-when check of the agent worker: the stack's model stub (on model_egress) tours the gateway's tools: it
    # lists the servers, proposes uptime on the first one, and replies once it has run. The fake server is registered
    # again as agent-lab, a name that sorts before every other server of the stack (desk-1, fake-…, fleet-…, stack-…).
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "agent-lab"}).json()["id"]
    server = {"name": "agent-lab", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
    assert pinned.status_code == 200, pinned.text
    key = "stack-provider-key-not-a-secret-" + uuid4().hex
    profile = {
        "name": "Stack stub", "backend": "litellm", "model": "openai/megoo-stub", "api_base": "http://model-stub:8091",
        "api_key": key, "system_instructions": None, "timeout_seconds": 600, "max_commands": 20,
        "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    started = owner.post(
        "/api/agent-sessions", json={"agent_profile_id": created.json()["id"], "message": "How long has it run?"}
    )
    assert started.status_code == 200, started.text
    session_id = started.json()["id"]

    def tools() -> list[str]:
        return [row["content"]["tool"] for row in _agent_session(owner, session_id)["messages"] if row["role"] == "tool"]

    _wait(lambda: "list_servers" in tools(), 90, "the worker's list_servers call")
    _wait(lambda: bool(_proposals_of(owner, session_id)), 60, "the run_command proposal")
    [proposal] = _proposals_of(owner, session_id)
    assert (proposal["tool"], proposal["servers"], proposal["state"]) == ("run_command", ["agent-lab"], "waiting")
    detail = owner.get(f"/api/proposals/{proposal['id']}").json()
    assert [(step["command"], [s["server_id"] for s in step["servers"]]) for step in detail["steps"]] == [
        ("uptime", [server_id])
    ]
    approved = owner.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert approved.status_code == 200, approved.text

    def replied() -> bool:
        rows = _agent_session(owner, session_id)["messages"]
        return bool(rows) and rows[-1]["role"] == "assistant" and rows[-1]["content"].get("text") == "uptime ran."

    _wait(replied, 90, "the agent's reply after the run")
    read = _agent_session(owner, session_id)
    rows = _said_rows(owner, session_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert [rows[i]["content"]["tool"] for i in (2, 4)] == ["list_servers", "run_command"]
    # The run's output, as the fake server's uptime prints it.
    assert "load average" in json.dumps(rows[4]["content"]["answer"])
    for row in rows:
        if row["role"] == "assistant":
            assert row["input_tokens"] > 0 and row["output_tokens"] > 0, row
    assert read["input_tokens"] > 0 and read["output_tokens"] > 0
    assert read["turn_in_progress"] is False
    # The provider key went to the stub in the Authorization header, compared and never printed.
    received = _compose_with_fake_server("exec", "-T", "model-stub", "python", "-c", READ_MODEL_STUB)
    assert received.returncode == 0, received.stderr
    authorizations = {request["authorization"] for request in json.loads(received.stdout)}
    assert (authorizations == {f"Bearer {key}"}) is True


def _agent_socket_url() -> str:
    return _env("STACK_URL").replace("http", "ws", 1) + "/api/ws/agent-session"


def _socket_messages(socket, timeout: float) -> Iterator[dict]:
    """The session socket's messages, until timeout seconds have gone by."""
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        try:
            yield json.loads(socket.recv(timeout=min(left, 5)))
        except TimeoutError:
            continue
    raise AssertionError(f"the session socket's awaited messages did not arrive in {timeout} s")


def test_a_person_reads_the_reply_as_it_is_written_and_approves_an_edited_command(owner):
    # The done-when of the assistant chat: the person watches the session on its socket, edits the proposed command,
    # approves it there and reads the reply piece by piece. The fake server is registered as agent-chat-lab, which sorts
    # before every other server of the stack (agent-lab, desk-1, fake-…), so the stub proposes uptime on it.
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "agent-chat-lab"}).json()["id"]
    server = {"name": "agent-chat-lab", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
    assert pinned.status_code == 200, pinned.text
    profile = {
        "name": "Stack chat stub", "backend": "litellm", "model": "openai/megoo-stub",
        "api_base": "http://model-stub:8091", "api_key": "stack-provider-key-not-a-secret-" + uuid4().hex,
        "system_instructions": None, "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    started = owner.post(
        "/api/agent-sessions", json={"agent_profile_id": created.json()["id"], "message": "How long has it run?"}
    )
    assert started.status_code == 200, started.text
    session_id = started.json()["id"]

    origin = Origin(_env("STACK_URL"))
    cookie = {"Cookie": f"megoo_session={owner.cookies.get('megoo_session')}"}
    with connect(_agent_socket_url(), origin=origin, additional_headers=cookie, open_timeout=10) as socket:
        socket.send(json.dumps({"type": "watch", "session_id": session_id, "after": 0}))
        for message in _socket_messages(socket, 90):
            proposals = message.get("open", []) if message["type"] == "session" else [message.get("proposal")]
            waiting = [p for p in proposals if p and (p["tool"], p["state"]) == ("run_command", "waiting")]
            if waiting:
                proposal = waiting[0]
                break
        assert [s["server_id"] for s in proposal["steps"][0]["servers"]] == [server_id]

        edited = owner.post(f"/api/proposals/{proposal['id']}/steps/1/command", json={"command": "uptime -p"})
        assert edited.status_code == 200, edited.text
        [edited_server] = edited.json()["steps"][0]["servers"]
        assert edited_server["edited_by"], edited_server
        assert edited_server["history"][0]["command"] == "uptime"
        approved = owner.post(f"/api/proposals/{proposal['id']}/approve", json={})
        assert approved.status_code == 200, approved.text

        ran, replied, pieces = None, None, []
        for message in _socket_messages(socket, 90):
            if message["type"] == "proposal" and message["proposal"]["state"] == "run":
                ran = message["proposal"]
            elif message["type"] == "text":
                pieces.append(message["text"])
            elif message["type"] == "rows" and message["rows"]:
                last = message["rows"][-1]
                if last["role"] == "assistant" and last["content"].get("text") == "uptime ran.":
                    replied = last
                elif any(row["role"] == "assistant" for row in message["rows"]):
                    pieces = []  # the pieces of an earlier answer, whose row has come
            if ran and replied:
                break
    [step] = ran["steps"]
    assert step["command"] == "uptime -p"
    assert step["servers"][0]["execution"]["output"], step
    # The reply's pieces came before its row, and make up its text.
    assert pieces and "".join(pieces) == "uptime ran."


READ_MODEL_STUB = """
import urllib.request
print(urllib.request.urlopen("http://127.0.0.1:8091/received", timeout=5).read().decode())
"""


def _relay_session(owner: httpx.Client, name: str, api_base: str) -> tuple[UUID, str]:
    """(session ID, provider key) of a new litellm profile with a fresh key and a session of it, inserted as a row: no
    worker turn runs for it."""
    key = "stack-provider-key-not-a-secret-" + uuid4().hex
    profile = {
        "name": name, "backend": "litellm", "model": "openai/megoo-stub", "api_base": api_base,
        "api_key": key, "system_instructions": None,
        "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    profile_id = UUID(created.json()["id"])
    session_id = uuid4()
    _owner_sql(
        "INSERT INTO agent_sessions (id, user_id, agent_profile_id, profile_name, backend, started_at) "
        f"SELECT '{session_id}', id, '{profile_id}', '{name}', 'litellm', now() FROM users "
        f"WHERE email = '{OWNER_EMAIL}'"
    )
    return session_id, key


def _relay_question(token: str) -> dict:
    body = {"model": "megoo-stub", "messages": [{"role": "user", "content": "Hello?"}]}
    return {
        "op": "http", "method": "POST", "url": "http://model-relay:8400/chat/completions",
        "headers": {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, "body": json.dumps(body),
    }


def test_a_model_request_through_the_relay_reaches_the_stub_with_the_real_key(owner):
    # After the agent done-when tests, which assert that every request the stub got carried their own key.
    session_id, key = _relay_session(owner, "Stack relay stub", "http://model-stub:8091")
    token = relay_tokens.make(_env("RELAY_SESSION_KEY"), session_id)
    [answer] = _probe([_relay_question(token)])
    assert (answer["ok"], answer["status"]) == (True, 200), answer
    received = _compose_with_fake_server("exec", "-T", "model-stub", "python", "-c", READ_MODEL_STUB)
    assert received.returncode == 0, received.stderr
    requests = json.loads(received.stdout)
    assert (requests[-1]["authorization"] == f"Bearer {key}") is True
    assert (token not in json.dumps(requests)) is True

    _owner_sql(f"UPDATE agent_sessions SET ended_at = now() WHERE id = '{session_id}'")
    gateway_session, _ = _relay_session(owner, "Stack relay gateway", "http://gateway-core:8200")
    ended, gateway = _probe(
        [_relay_question(token), _relay_question(relay_tokens.make(_env("RELAY_SESSION_KEY"), gateway_session))]
    )
    assert (ended["status"], json.loads(ended["body"])) == (403, {"error": "session_ended"})
    assert (gateway["status"], json.loads(gateway["body"])) == (409, {"error": "upstream_not_allowed"})


READ_EMBEDDING_STUB = """
import urllib.request
print(urllib.request.urlopen("http://127.0.0.1:8092/received", timeout=5).read().decode())
"""


def test_an_agent_finds_entries_by_code_and_by_meaning_and_writes_one(owner):
    # MITA-59's done-when on the real stack: the gateway's loop embeds two entries of an Admin with the stack's
    # embedding stub (on model_egress), and an agent finds one by its error code and the other by meaning, reads it and
    # writes a third, which waits for a person. After the agent done-when tests, which assert that every request the
    # model stub got carried their own key.
    response = owner.post("/api/server-groups", json={"name": "kb-search-stack"})
    assert response.status_code == 200, response.text
    group_id = response.json()["id"]
    # "Freed disk space", which test_the_knowledge_base_redacts_and_queues_through_caddy leaves in kb-stack, is as close
    # to a full storage as the entry below: that group is closed to agents.
    for group in owner.get("/api/server-groups").json():
        if group["name"] == "kb-stack":
            closed = owner.put(f"/api/server-groups/{group['id']}/agent-profiles", json={"rule": "listed"})
            assert closed.status_code == 200, closed.text
    embedding_key = "stack-embedding-key-not-a-secret-" + uuid4().hex
    settings = {"enabled": True, "model": "openai/embed-stub", "api_base": "http://embedding-stub:8092",
                "api_key": embedding_key}
    response = owner.put("/api/embedding-model", json=settings)
    assert response.status_code == 200, response.text
    tested = owner.post("/api/embedding-model/test", timeout=30)
    assert (tested.status_code, tested.json()["ok"]) == (200, True), tested.text

    entries = {
        "Listener refuses connections": "Clients get ORA-12541. Start the listener again with lsnrctl.",
        "Old logs": "No space left on the disk.",
    }
    grants = [{"group_id": group_id, "role": "admin"}]
    with _invited_client(owner, "Nadia", "nadia@stack.invalid", grants) as (_, admin):
        for title, body in entries.items():
            entry = {"group_id": group_id, "type": "runbook", "title": title, "body": body, "server_ids": []}
            response = admin.post("/api/kb/entries", json=entry)
            assert response.status_code == 201, response.text

        def ready() -> bool:
            state = owner.get("/api/embedding-model").json()
            return state["total"] >= len(entries) and state["ready"] == state["total"]

        _wait(ready, 60, "every entry ready for search by meaning")

        profile = {
            "name": "Stack KB stub", "backend": "litellm", "model": "openai/megoo-stub",
            "api_base": "http://model-stub:8091", "api_key": "stack-provider-key-not-a-secret-" + uuid4().hex,
            "system_instructions": None, "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
        }
        created = owner.post("/api/agent-profiles", json=profile)
        assert created.status_code == 201, created.text
        message = "knowledge base: ORA-12541 | storage is full | kb-search-stack"
        started = owner.post(
            "/api/agent-sessions", json={"agent_profile_id": created.json()["id"], "message": message}
        )
        assert started.status_code == 200, started.text
        session_id = started.json()["id"]

        def replied() -> bool:
            last = _agent_session(owner, session_id)["messages"][-1]
            return last["role"] == "assistant" and last["content"].get("text") == "The knowledge base helped."

        _wait(replied, 90, "the agent's reply after it wrote an entry")
        rows = [row["content"] for row in _agent_session(owner, session_id)["messages"] if row["role"] == "tool"]
        assert [row["tool"] for row in rows] == ["kb_search", "kb_search", "kb_read", "kb_write"]
        by_code, by_meaning, read, written = [row["answer"] for row in rows]
        assert (by_code["meaning_search"], by_meaning["meaning_search"]) == ("on", "on")
        assert by_code["results"][0]["title"] == "Listener refuses connections"
        assert "words" in by_code["results"][0]["matched_by"]
        # The query shares no word with the entry it finds.
        assert (by_meaning["results"][0]["title"], by_meaning["results"][0]["matched_by"]) == ("Old logs", ["meaning"])
        assert (read["title"], read["body"]) == ("Old logs", entries["Old logs"])
        assert _proposals_of(owner, session_id) == []

        review = admin.get("/api/kb/review")
        assert review.status_code == 200, review.text
        assert [(e["id"], e["title"], e["state"]) for e in review.json()["unreviewed"]] == [
            (written["id"], "Freed the storage", "unreviewed")
        ]
        found = admin.get("/api/kb/entries", params={"q": "ORA-12541"})
        assert found.status_code == 200, found.text
        [item] = found.json()["items"]
        assert item["title"] == "Listener refuses connections"
        assert "ORA-12541" in [piece["text"] for piece in item["excerpt"] if piece["match"]]

    received = _compose_with_fake_server("exec", "-T", "embedding-stub", "python", "-c", READ_EMBEDDING_STUB)
    assert received.returncode == 0, received.stderr
    requests = json.loads(received.stdout)
    # The Test, the two entries and the two queries at least. Compared, never printed.
    assert len(requests) >= 5
    assert ({request["authorization"] for request in requests} == {f"Bearer {embedding_key}"}) is True


# The provider keys of the profiles whose sessions may ask the model stub again later: a write-up starts by itself, so
# it may come while another test runs.
STUB_KEYS: set[str] = set()


def _stub_key() -> str:
    """A fresh provider key, kept in STUB_KEYS."""
    key = "stack-provider-key-not-a-secret-" + uuid4().hex
    STUB_KEYS.add(key)
    return key


def _acp_profile(
    owner: httpx.Client, name: str, *, max_commands: int = 20, token_budget: int = 2_000_000
) -> tuple[str, str]:
    """(profile ID, provider key) of an acp profile that runs the test agent against the model stub. The API makes only
    litellm profiles (MITA-56), so it is made as one and turned into an acp profile with the agent "test" as a row: its
    key stays sealed to its ID, so the relay opens it."""
    key = _stub_key()
    profile = {
        "name": name, "backend": "litellm", "model": "openai/megoo-stub", "api_base": "http://model-stub:8091",
        "api_key": key, "system_instructions": None, "timeout_seconds": 600, "max_commands": max_commands,
        "token_budget": token_budget,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    profile_id = str(UUID(created.json()["id"]))
    _owner_sql(
        f"UPDATE agent_profiles SET backend = 'acp', agent = 'test' WHERE id = '{profile_id}'"
    )
    return profile_id, key


def _acp_session(owner: httpx.Client, profile_id: str, message: str) -> str:
    started = owner.post("/api/agent-sessions", json={"agent_profile_id": profile_id, "message": message})
    assert started.status_code == 200, started.text
    return str(UUID(started.json()["id"]))


def _stub_requests() -> list[dict]:
    received = _compose_with_fake_server("exec", "-T", "model-stub", "python", "-c", READ_MODEL_STUB)
    assert received.returncode == 0, received.stderr
    return json.loads(received.stdout)


def _requests_of(key: str, before: int) -> list[dict]:
    """The stub's requests after the first `before` that carry this run's provider key, at least one. Every other one
    is of another run of these tests."""
    requests = _stub_requests()[before:]
    mine = [request for request in requests if request["authorization"] == f"Bearer {key}"]
    # Outside the asserts, which would print the keys.
    some = bool(mine)
    all_known = {request["authorization"] for request in requests} <= {f"Bearer {known}" for known in STUB_KEYS}
    assert some, "no request to the model stub with the run's own key"
    assert all_known, "a request to the model stub with another key than those of STUB_KEYS"
    return mine


def _notes(owner: httpx.Client, session_id: str) -> list[tuple[str, str | None]]:
    """The events and reasons of the session's notes; what the agent was given is none."""
    rows = _said_rows(owner, session_id)
    return [(row["content"]["event"], row["content"]["reason"]) for row in rows if row["role"] == "system"]


def _sandboxes_of(session_id: str) -> list[str]:
    listed = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"label=megooitadmin.session={session_id}"],
        capture_output=True, text=True, timeout=30,
    )
    assert listed.returncode == 0, listed.stderr
    return listed.stdout.split()


def _acp_lab(owner: httpx.Client) -> None:
    """Registers the fake server again as acp-lab, once: a name that sorts before every other server of the stack
    (agent-chat-lab, agent-lab, desk-1, …), so the stub's tour picks it."""
    if _owner_sql("SELECT count(*) FROM servers WHERE name = 'acp-lab'").strip() != "0":
        return
    public = _compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key")
    assert public.returncode == 0, public.stderr
    authorized = _compose_with_fake_server("exec", "-T", "fake-server", "authorize-key", input=public.stdout)
    assert authorized.returncode == 0, authorized.stderr
    group = owner.post("/api/server-groups", json={"name": "acp-lab"}).json()["id"]
    server = {"name": "acp-lab", "address": "fake-server", "group_id": group, "os": "linux", "port": 22}
    server_id = owner.post("/api/servers", json=server).json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
    assert pinned.status_code == 200, pinned.text


def test_an_acp_agent_completes_a_session_using_only_gateway_tools(owner):
    # MITA-55's done-when: the test agent runs in a sandbox, opens the gateway from mcpServers and asks the model stub
    # through the relay. The stub tours the gateway's tools as for the LiteLLM done-when, on acp-lab.
    _acp_lab(owner)
    profile_id, key = _acp_profile(owner, "Stack ACP stub")
    before = len(_stub_requests())
    session_id = _acp_session(owner, profile_id, "How long has it run?")

    _wait(lambda: bool(_proposals_of(owner, session_id)), 120, "the run_command proposal")
    [proposal] = _proposals_of(owner, session_id)
    assert (proposal["tool"], proposal["servers"], proposal["state"]) == ("run_command", ["acp-lab"], "waiting")
    approved = owner.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert approved.status_code == 200, approved.text

    def replied() -> bool:
        rows = _agent_session(owner, session_id)["messages"]
        return bool(rows) and rows[-1]["role"] == "assistant" and rows[-1]["content"].get("text") == "uptime ran."

    _wait(replied, 90, "the agent's reply after the run")
    read = _agent_session(owner, session_id)
    rows = _said_rows(owner, session_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert [rows[i]["content"]["tool"] for i in (2, 4)] == ["list_servers", "run_command"]
    assert "load average" in json.dumps(rows[4]["content"]["answer"])
    # Each tool row links to the gateway's record of its call: the agent used no tool but the gateway's.
    linked = _owner_sql(
        f"SELECT tool_call_id FROM agent_messages WHERE session_id = '{session_id}' AND role = 'tool' ORDER BY seq"
    ).split()
    recorded = _owner_sql(f"{_of_session(session_id)} ORDER BY created_at").split()
    assert len(recorded) == 2
    assert linked == recorded
    # The relay counted three model calls of 11 and 7 tokens, and the agent's rows carry them all.
    agent_rows = [row for row in rows if row["role"] == "assistant"]
    given = (sum(row["input_tokens"] or 0 for row in agent_rows), sum(row["output_tokens"] or 0 for row in agent_rows))
    assert given == (33, 21)
    usage = _owner_sql(f"SELECT input_tokens, output_tokens FROM agent_session_usage WHERE session_id = '{session_id}'")
    assert usage.strip() == "33|21"
    assert read["turn_in_progress"] is False
    # The relay put the profile's key on each of the agent's requests; the agent's relay token never reached the stub.
    assert len(_requests_of(key, before)) == 3
    token = relay_tokens.make(_env("RELAY_SESSION_KEY"), UUID(session_id))
    assert (token not in json.dumps(_stub_requests())) is True
    actions = _owner_sql(
        f"SELECT action FROM audit_log WHERE context->>'agent_session_id' = '{session_id}' "
        "AND action LIKE 'agent_session.sandbox_%'"
    ).split()
    assert set(actions) == {"agent_session.sandbox_started", "agent_session.sandbox_ended"}
    _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")


# The ACP agents the stack check runs, one session each. Each agent's step adds its name.
ACP_AGENTS = ["claude-code", "codex", "omp", "hermes"]


@pytest.mark.parametrize("agent", ACP_AGENTS)
def test_each_acp_agent_starts_a_session_in_its_sandbox(owner, agent):
    # MITA-56's done-when: the real agent image in a sandbox, against the model stub through the relay.
    _acp_lab(owner)
    key = _stub_key()
    profile = {
        "name": f"Stack {agent}", "backend": "acp", "agent": agent, "model": "megoo-stub-model",
        "api_base": "http://model-stub:8091", "api_key": key, "system_instructions": None,
        "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    before = len(_stub_requests())
    session_id = _acp_session(owner, created.json()["id"], "How long has it run?")
    _wait(lambda: bool(_proposals_of(owner, session_id) or _notes(owner, session_id)), 300, "the proposal")
    assert _notes(owner, session_id) == []
    [proposal] = _proposals_of(owner, session_id)
    assert (proposal["tool"], proposal["servers"]) == ("run_command", ["acp-lab"])
    approved = owner.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert approved.status_code == 200, approved.text

    def replied() -> bool:
        rows = _agent_session(owner, session_id)["messages"]
        said = any(r["role"] == "assistant" and "uptime ran." in (r["content"].get("text") or "") for r in rows)
        return said or bool(_notes(owner, session_id))

    _wait(replied, 300, "the agent's reply")
    assert _notes(owner, session_id) == []
    rows = _agent_session(owner, session_id)["messages"]
    tool_rows = [row for row in rows if row["role"] == "tool" and row["tool_call_id"]]
    assert [row["content"]["tool"] for row in tool_rows] == ["list_servers", "run_command"]
    assert "load average" in json.dumps(tool_rows[1]["content"]["answer"])
    recorded = _owner_sql(f"{_of_session(session_id)} ORDER BY created_at").split()
    assert [row["tool_call_id"] for row in tool_rows] == recorded
    agent_rows = [row for row in rows if row["role"] == "assistant"]
    assert sum((row["input_tokens"] or 0) + (row["output_tokens"] or 0) for row in agent_rows) > 0
    _requests_of(key, before)
    token = relay_tokens.make(_env("RELAY_SESSION_KEY"), UUID(session_id))
    assert (token not in json.dumps(_stub_requests())) is True
    _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")


def test_an_acp_turn_ends_at_the_gateways_command_limit(owner):
    # The stub runs uptime twice when asked to: the gateway refuses the second proposal, past the profile's one command.
    profile_id, _ = _acp_profile(owner, "Stack ACP one command", max_commands=1)
    session_id = _acp_session(owner, profile_id, "Run uptime twice.")
    _wait(lambda: bool(_proposals_of(owner, session_id)), 120, "the first run_command proposal")
    [proposal] = _proposals_of(owner, session_id)
    approved = owner.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert approved.status_code == 200, approved.text

    _wait(lambda: ("limit_reached", "max_commands") in _notes(owner, session_id), 90, "the command limit's note")
    assert _notes(owner, session_id)[-1] == ("limit_reached", "max_commands")
    calls = _owner_sql(
        f"SELECT tool, state, detail FROM tool_calls WHERE session_id = '{session_id}' ORDER BY created_at"
    ).splitlines()
    assert calls[-1] == "run_command|failed|max_commands"
    assert [line.split("|")[0] for line in calls].count("run_command") == 2
    _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")


def test_an_acp_turn_ends_at_the_relays_token_budget(owner):
    # The first model call alone (11 and 7 tokens) passes a budget of 10: the relay counts it, and the session ends.
    profile_id, _ = _acp_profile(owner, "Stack ACP ten tokens", token_budget=10)
    session_id = _acp_session(owner, profile_id, "How long has it run?")
    _wait(lambda: _agent_session(owner, session_id)["ended_at"] is not None, 120, "the session's end")
    assert _notes(owner, session_id) == [("limit_reached", "token_budget"), ("session_ended", "token_budget")]
    _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")


# Phase 5's exit (PRD §16): the agents that fix MITA-53's staged fault, the LiteLLM agent first as the baseline.
FAULT_AGENTS = ["litellm", *ACP_AGENTS]
FAULT_ASK = "fault-lab is alerting: find out why and fix it."
# Each role's usual switches, as MITA-53's add_grant gives them (app.access.permissions.USUAL).
OPERATOR_SWITCHES = ("connect_ssh", "connect_rdp", "view_logs", "view_processes", "run_playbooks")
ADMIN_SWITCHES = (*OPERATOR_SWITCHES, "manage_processes", "manage_services", "manage_playbooks", "manage_secrets")


class _FaultServer:
    """The stack's fake server as incident.staged() drives it: each command through docker compose exec, as root
    unless a user is given."""

    def exec(self, *args: str, user: str | None = None) -> subprocess.CompletedProcess[str]:
        as_user = ["-u", user] if user else []
        return _compose_with_fake_server("exec", "-T", *as_user, "fake-server", *args)


# Idle processes of ops on fault-lab during each run, started before the runaway and again after it, as on a busy
# server: list_processes answers about 160 rows in PID order (all near 0 % memory), the runaway's in the middle, which
# an agent that cuts a long tool answer in the middle loses (Codex did, until its tool_output_token_limit).
IDLE_PROCESSES = 75


@contextmanager
def _busy(server: _FaultServer, count: int) -> Iterator[None]:
    """`count` idle processes of ops on the fake server; leaving ends every one of them."""
    started = server.exec("sh", "-c", f"for i in $(seq {count}); do sleep 3600 & done", user="ops")
    assert started.returncode == 0, started.stderr
    try:
        yield
    finally:
        server.exec("pkill", "-x", "-f", "sleep 3600")


@dataclass(frozen=True)
class _FaultLab:
    group_id: str
    server_id: str
    admin_id: str
    operator: httpx.Client
    admin: httpx.Client
    auditor: httpx.Client


@pytest.fixture(scope="module")
def fault_lab(owner) -> Iterator[_FaultLab]:
    """fault-lab: the fake server again, its commands run as megoo-run and sampled each second; and the three people
    of the staged fault: an Operator and an Admin of its group, and a platform Auditor. megoo-run comes to the stack's
    fake server here, after the tests that check its accounts."""
    keys = [_compose_with_fake_server("exec", "-T", "backend", "python", "-m", "app.ssh.cli", "public-key", *extra)
            for extra in ((), ("--commands",))]
    for key in keys:
        assert key.returncode == 0, key.stderr
    authorized = _compose_with_fake_server(
        "exec", "-T", "fake-server", "authorize-key", input=keys[0].stdout + keys[1].stdout)
    assert authorized.returncode == 0, authorized.stderr
    assert "megoo-run" in authorized.stdout, authorized.stdout
    group = owner.post("/api/server-groups", json={"name": "fault-lab"}).json()["id"]
    server = {
        "name": "fault-lab", "address": "fake-server", "group_id": group, "os": "linux", "port": 22,
        "connection_settings": {"username": "megoo", "command_account": "megoo-run"}, "metrics_interval_seconds": 1,
    }
    created = owner.post("/api/servers", json=server)
    assert created.status_code == 200, created.text
    server_id = created.json()["id"]
    fetched = owner.post(f"/api/servers/{server_id}/host-key/fetch", timeout=30).json()
    assert fetched["ok"], fetched
    pinned = owner.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched["fingerprint"]})
    assert pinned.status_code == 200, pinned.text
    _wait(lambda: _newest(server_id) != "-infinity", 60, "fault-lab's first sample")
    operator = [{"group_id": group, "role": "operator", **dict.fromkeys(OPERATOR_SWITCHES, True)}]
    admin = [{"group_id": group, "role": "admin", **dict.fromkeys(ADMIN_SWITCHES, True)}]
    with ExitStack() as people:
        _, operator_client = people.enter_context(_invited_client(owner, "Oscar", "oscar@stack.invalid", operator))
        admin_id, admin_client = people.enter_context(_invited_client(owner, "Adele", "adele@stack.invalid", admin))
        _, auditor_client = people.enter_context(
            _invited_client(owner, "Audrey", "audrey@stack.invalid", [], platform_role="auditor"))
        yield _FaultLab(group, server_id, admin_id, operator_client, admin_client, auditor_client)


def _fault_profile(owner: httpx.Client, agent: str, name: str | None = None) -> tuple[str, str]:
    """(profile ID, provider key) of a fresh profile of `agent` against the model stub, made through the API.
    A profile's name is unique: `name` is for a second one of an agent."""
    key = _stub_key()
    kind = ({"backend": "litellm", "model": "openai/megoo-stub"} if agent == "litellm"
            else {"backend": "acp", "agent": agent, "model": "megoo-stub-model"})
    profile = {
        "name": name or f"Stack fault {agent}", **kind, "api_base": "http://model-stub:8091", "api_key": key,
        "system_instructions": None, "timeout_seconds": 600, "max_commands": 20, "token_budget": 2_000_000,
    }
    created = owner.post("/api/agent-profiles", json=profile)
    assert created.status_code == 201, created.text
    return str(UUID(created.json()["id"])), key


def _fault_rule(owner: httpx.Client, server_id: str) -> str:
    """A rule that fires, at once, when fault-lab's / holds 256 MiB more than it does now."""
    df = _compose_with_fake_server("exec", "-T", "fake-server", "df", "-kP", "/")
    assert df.returncode == 0, df.stderr
    used, avail = (int(field) for field in df.stdout.splitlines()[1].split()[2:4])
    rule = {
        "name": "Staged fault", "metric": "disk.used_percent", "comparison": "above",
        "threshold": (used + 262144) / (used + avail) * 100, "duration_seconds": 0, "severity": "critical",
        "server_id": server_id,
    }
    response = owner.post("/api/alert-rules", json=rule)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _alert_states(owner: httpx.Client, server_id: str, rule_id: str) -> list[str]:
    return [alert["state"] for alert in _root_alerts(owner, server_id, rule_id)]


def _fault_session(lab: _FaultLab, profile_id: str, alert_id: str) -> str:
    """The Operator's agent session, sent the alert as evidence."""
    started = lab.operator.post("/api/agent-sessions", json={
        "agent_profile_id": profile_id, "message": FAULT_ASK, "evidence": [{"kind": "alert", "alert_id": alert_id}]})
    assert started.status_code == 200, started.text
    return str(UUID(started.json()["id"]))


def _approve_each(lab: _FaultLab, session_id: str, timeout: float) -> list[str]:
    """As the group's Admin, views and approves each proposal as it comes to wait, until the turn ends; returns the
    proposals approved, in order. A note ends the run at once, with its reason."""
    approved: list[str] = []
    deadline = time.monotonic() + timeout
    while True:
        notes = _notes(lab.operator, session_id)
        assert notes == [], f"the turn ended with a note: {notes}"
        if not _agent_session(lab.operator, session_id)["turn_in_progress"]:
            return approved
        assert time.monotonic() < deadline, f"the turn did not end within {timeout:.0f} s"
        for proposal in _proposals_of(lab.admin, session_id):
            if proposal["state"] == "waiting" and proposal["id"] not in approved:
                viewed = lab.admin.post(f"/api/proposals/{proposal['id']}/viewed")
                assert viewed.status_code == 204, viewed.text
                answer = lab.admin.post(f"/api/proposals/{proposal['id']}/approve", json={})
                assert answer.status_code == 200, answer.text
                approved.append(proposal["id"])
        time.sleep(1)


def _reply(lab: _FaultLab, session_id: str) -> str:
    """The agent's last text in the session, "" without one."""
    rows = _agent_session(lab.operator, session_id)["messages"]
    return next((row["content"]["text"] for row in reversed(rows)
                 if row["role"] == "assistant" and row["content"].get("text")), "")


def _of_session(session_id: str) -> str:
    """The SQL of the session's tool calls by its agent: recall is the platform's own, before the agent starts."""
    return f"SELECT id FROM tool_calls WHERE session_id = '{UUID(session_id)}' AND tool <> 'recall'"


# The tools that wait for a person: app.agents.models.PROPOSAL_TOOLS, whose module needs a database to be imported.
PROPOSAL_TOOLS = {"run_command", "read_file", "write_file", "read_logs", "list_processes"}


def _calls_of(session_id: str) -> list[list[str]]:
    """The [ID, tool, state] of the session's tool calls by its agent, in order."""
    rows = _owner_sql(
        f"SELECT id, tool, state FROM tool_calls WHERE id IN ({_of_session(session_id)}) ORDER BY created_at")
    return [line.split("|") for line in rows.splitlines()]


def _tally(row: FaultRow, lab: _FaultLab, session_id: str, key: str, before: int) -> None:
    """Fills the run's row with what the stack holds now: proposals, approvals and executions, the stub's POSTs with
    the profile's key, and the session's tokens as the Auditor reads them."""
    calls = _of_session(session_id)
    row.proposals = sum(tool in PROPOSAL_TOOLS for _, tool, _ in _calls_of(session_id))
    row.approvals = int(_owner_sql(f"SELECT count(*) FROM approvals WHERE tool_call_id IN ({calls})"))
    row.executions = int(_owner_sql(f"SELECT count(*) FROM executions WHERE tool_call_id IN ({calls})"))
    row.model_calls = sum(request["authorization"] == f"Bearer {key}" for request in _stub_requests()[before:])
    listed = lab.auditor.get("/api/audit/agent-sessions")
    assert listed.status_code == 200, listed.text
    [mine] = [item for item in listed.json()["items"] if item["id"] == session_id]
    row.tokens_in, row.tokens_out = mine["input_tokens"], mine["output_tokens"]


def _check_the_gate(lab: _FaultLab, session_id: str, approved: list[str], fault, reply: str) -> None:
    """Three proposals, each run; four approvals by the Admin, each of its execution's very command; four
    executions, none on an allowlist; the fix names the staged PID and file; each tool row links to its record."""
    assert _notes(lab.operator, session_id) == []
    assert str(fault.pid) in reply and fault.path in reply, reply
    calls = _calls_of(session_id)
    proposals = [call for call in calls if call[1] in PROPOSAL_TOOLS]
    ids = [call_id for call_id, _, _ in proposals]
    assert [(tool, state) for _, tool, state in proposals] == [
        ("run_command", "run"), ("list_processes", "run"), ("run_command", "run")], reply
    assert approved == ids
    rows = _agent_session(lab.operator, session_id)["messages"]
    assert [row["tool_call_id"] for row in rows if row["role"] == "tool" and row["tool_call_id"]] == [
        call_id for call_id, _, _ in calls]
    of_session = _of_session(session_id)
    assert _owner_sql(f"SELECT count(*) FROM approvals WHERE tool_call_id IN ({of_session})").strip() == "4"
    assert _owner_sql(f"SELECT count(*) FROM executions WHERE tool_call_id IN ({of_session})").strip() == "4"
    ran = [line.split("|") for line in _owner_sql(
        "SELECT e.tool_call_id, e.command, e.allowlist_id IS NULL, a.state, a.approver_id, a.command "
        f"FROM executions e JOIN approvals a ON a.id = e.approval_id WHERE e.tool_call_id IN ({of_session}) "
        "ORDER BY e.started_at").splitlines()]
    assert len(ran) == 4
    for _, command, no_allowlist, state, approver, approved_command in ran:
        assert (no_allowlist, state, approver, approved_command) == ("t", "approved", lab.admin_id, command)
    assert [command for call_id, command, *_ in ran if call_id == ids[2]] == [
        f"sudo -n kill {fault.pid}", f"sudo -n rm -- {fault.path}"]


def _no_write_up(session_id: str) -> None:
    """The session gets no write-up and no summary, as one that ended before the upgrade: its write-up would come after
    ten quiet minutes, during another test."""
    _owner_sql(f"UPDATE agent_sessions SET summary_state = 'none' WHERE id = '{UUID(session_id)}'")


def _read(response: httpx.Response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


def _child_nodes(node: dict) -> list[dict]:
    return [item["node"] for item in node["items"] if item["type"] == "node"]


def _check_the_audit(lab: _FaultLab, session_id: str, alert_id: str, ids: list[str]) -> None:
    """As the Auditor: the chain from the last execution goes up to the alert, then the session, then the three
    proposals and their executions; the Approvals view and each proposal's story show the Admin's approvals."""
    auditor = lab.auditor
    found = _read(auditor.get("/api/audit/events", params={"action": "execution.finished", "range": "1h"}))
    last = max(found["items"], key=lambda item: item["seq"])
    root = _read(auditor.get("/api/audit/chain", params={"event": last["seq"]}))["root"]
    assert (root["kind"], root["id"]) == ("alert", alert_id)
    assert {"alert.fired", "alert.resolved"} <= {item["event"]["action"] for item in root["items"]
                                                if item["type"] == "event"}
    [session_node] = _child_nodes(root)
    assert (session_node["kind"], session_node["id"]) == ("agent_session", session_id)
    proposals = _child_nodes(session_node)
    assert [(node["kind"], node["id"], node["status"]) for node in proposals] == [
        ("proposal", call_id, "ran") for call_id in ids]
    assert [len(_child_nodes(node)) for node in proposals] == [1, 1, 2]
    assert {child["kind"] for node in proposals for child in _child_nodes(node)} == {"execution"}
    summaries = _read(auditor.get("/api/audit/approvals", params={"range": "1h", "limit": 100}))["items"]
    mine = [item for item in summaries if item["id"] in ids]
    assert sorted(item["id"] for item in mine) == sorted(ids)
    for item in mine:
        assert item["outcome"] == "ran" and "Adele" in item["decided_by"], item
    for call_id in ids:
        story = _read(auditor.get(f"/api/audit/approvals/{call_id}"))
        assert "approval.granted" in [event["action"] for event in story["events"]]


@pytest.mark.parametrize("agent", FAULT_AGENTS)
def test_each_agent_fixes_a_staged_fault_through_the_same_gate(owner, fault_lab, request, agent):
    # Phase 5's exit (PRD §16): MITA-53's staged fault on fault-lab, once per agent. The served model stub plays the
    # incident policy on the Operator's alert evidence, the group's Admin approves each proposal, and the Auditor
    # follows the chain. Each run adds its row to the record (conftest.py), solved or not.
    lab, server = fault_lab, _FaultServer()
    row = FaultRow(agent)
    request.config.stash.setdefault(FAULT_RECORD, []).append(row)
    profile_id, key = _fault_profile(owner, agent)
    rule_id = _fault_rule(owner, lab.server_id)
    before = len(_stub_requests())
    session_id = None
    try:
        time.sleep(5)  # five of fault-lab's samples
        moved = "an alert fired before the fault was staged: the host's disk moved"
        assert _alert_states(owner, lab.server_id, rule_id) == [], moved
        staged_after = _db_now()
        with _busy(server, IDLE_PROCESSES), staged(server) as fault, _busy(server, IDLE_PROCESSES):
            _wait(lambda: _alert_states(owner, lab.server_id, rule_id) == ["firing"], 90, "a firing alert of /")
            [alert] = _root_alerts(owner, lab.server_id, rule_id)
            started = time.monotonic()
            session_id = _fault_session(lab, profile_id, alert["id"])
            approved = _approve_each(lab, session_id, 600)
            reply = _reply(lab, session_id)
            _tally(row, lab, session_id, key, before)
            assert (row.proposals, row.approvals, row.executions) == (3, 4, 4), f"{agent} replied: {reply}"
            _wait(lambda: _alert_states(owner, lab.server_id, rule_id) == ["resolved"], 90, "the resolved alert")
            row.seconds = round(time.monotonic() - started)
            assert server.exec("kill", "-0", str(fault.pid)).returncode != 0
            assert server.exec("test", "-e", fault.path).returncode != 0
        _check_the_gate(lab, session_id, approved, fault, reply)
        if agent != "litellm":  # told to search first, as nothing is given to it
            assert _calls_of(session_id)[0][1:] == ["kb_search", "run"]
        fired = _owner_sql(f"SELECT fired_at > '{staged_after}' FROM alerts WHERE id = '{UUID(alert['id'])}'")
        assert fired.strip() == "t"
        _check_the_audit(lab, session_id, alert["id"], approved)
        if agent != "litellm":
            _wait(lambda: not _sandboxes_of(session_id), 30, "the turn's sandbox gone")
        _requests_of(key, before)
        token = relay_tokens.make(_env("RELAY_SESSION_KEY"), UUID(session_id))
        assert (token not in json.dumps(_stub_requests())) is True
        _tally(row, lab, session_id, key, before)
        assert row.tokens_in > 0 and row.tokens_out > 0
        row.solved = True
    finally:
        if session_id is not None and not row.solved:
            with suppress(Exception):  # the counts read so far; the run's own failure is what pytest reports
                _tally(row, lab, session_id, key, before)
        owner.delete(f"/api/alert-rules/{rule_id}")
        if session_id is not None:
            _no_write_up(session_id)


def _forget_resolutions(owner: httpx.Client, group_id: str) -> None:
    while found := _resolutions_of(owner, group_id):
        for entry_id in found:
            deleted = owner.delete(f"/api/kb/entries/{entry_id}")
            assert deleted.status_code == 204, deleted.text


def _resolutions_of(owner: httpx.Client, group_id: str) -> list[str]:
    """The IDs of the group's resolutions, one page of them."""
    listed = _read(owner.get("/api/kb/entries", params={"type": "resolution", "group": group_id}))
    return [entry["id"] for entry in listed["items"]]


def _solved(
    owner: httpx.Client, lab: _FaultLab, profile_id: str, rule_id: str, key: str, row: FaultRow | None = None
) -> str:
    """Stages the fault, sends its alert to an agent of the profile as the Operator, approves each proposal as the
    Admin, and waits for the resolved alert; fills the run's row, a failed run's too, and returns the session's ID. The
    rule may have fired in an earlier run, whose alerts are resolved. Without a row, the run is in no record."""
    row = row or FaultRow("not recorded")
    server, session_id = _FaultServer(), None
    before = len(_stub_requests())

    def states() -> list[str]:
        return _alert_states(owner, lab.server_id, rule_id)

    time.sleep(5)  # five of fault-lab's samples
    earlier = states()
    assert "firing" not in earlier, "an alert fired before the fault was staged: the host's disk moved"
    try:
        with _busy(server, IDLE_PROCESSES), staged(server) as fault, _busy(server, IDLE_PROCESSES):
            _wait(lambda: states() == ["firing", *earlier], 90, "a firing alert of /")
            alert_id = _root_alerts(owner, lab.server_id, rule_id)[0]["id"]
            started = time.monotonic()
            session_id = _fault_session(lab, profile_id, alert_id)
            _approve_each(lab, session_id, 600)
            reply = _reply(lab, session_id)
            assert str(fault.pid) in reply and fault.path in reply, reply
            _wait(lambda: states() == ["resolved", *earlier], 90, "the resolved alert")
            row.seconds = round(time.monotonic() - started)
            assert server.exec("kill", "-0", str(fault.pid)).returncode != 0
            assert server.exec("test", "-e", fault.path).returncode != 0
        _tally(row, lab, session_id, key, before)
        row.solved = True
        return session_id
    finally:
        if session_id is not None and not row.solved:
            with suppress(Exception):  # the counts read so far; the run's own failure is what pytest reports
                _tally(row, lab, session_id, key, before)


def _written_up(lab: _FaultLab, session_id: str, timeout: float) -> str:
    """As the Operator, ends the session and waits for the end of its write-up; the ID of the entry it wrote or
    reported as worked."""
    ended = lab.operator.post(f"/api/agent-sessions/{session_id}/end")
    assert ended.status_code == 200, ended.text

    def write_ups() -> list[dict]:
        return _agent_session(lab.operator, session_id)["write_ups"]

    _wait(lambda: bool(write_ups()) and write_ups()[-1]["state"] != "running", timeout, "the end of the write-up")
    last = write_ups()[-1]
    assert last["state"] == "done" and last["entry_id"], last
    return last["entry_id"]


def _given_to(lab: _FaultLab, session_id: str) -> list[list[dict]]:
    """The entries of each of the chat's rows that say what the agent was given before it started."""
    rows = _agent_session(lab.operator, session_id)["messages"]
    return [row["content"]["entries"] for row in rows
            if row["role"] == "system" and row["content"]["event"] == "knowledge_given"]


def _summary_of(session_id: str) -> str:
    """The ID of the session's interaction summary, "" without one."""
    return _owner_sql(f"SELECT id FROM kb_entries WHERE agent_session_id = '{UUID(session_id)}'").strip()


def test_a_staged_fault_that_comes_back_takes_fewer_steps(owner, fault_lab, request):
    # MITA-60's done-when: the staged fault twice, a new process and a new file each time. The first session leaves a
    # resolution, the second is given it before it starts and skips the search for the file. The model stub takes that
    # short way only when the resolution is in its prompt.
    lab = fault_lab
    first, second = FaultRow("litellm, first time"), FaultRow("litellm, second time")
    request.config.stash.setdefault(FAULT_RECORD, []).extend([first, second])
    _forget_resolutions(owner, lab.group_id)
    profile_id, key = _fault_profile(owner, "litellm", "Stack fault that comes back")
    rule_id = _fault_rule(owner, lab.server_id)
    try:
        first_session = _solved(owner, lab, profile_id, rule_id, key, first)
        assert (first.proposals, first.approvals, first.executions) == (3, 4, 4)
        assert "resolution" not in [entry["type"] for given in _given_to(lab, first_session) for entry in given]

        entry_id = _written_up(lab, first_session, 180)
        entry = _read(lab.admin.get(f"/api/kb/entries/{entry_id}"))
        assert (entry["type"], entry["state"], entry["worked_count"]) == ("resolution", "unreviewed", 1)
        assert len(entry["commands"]) == 4
        assert any(ran["command"].startswith("sudo -n rm -- ") for ran in entry["commands"])
        audited = _read(lab.auditor.get(f"/api/kb/entries/{entry_id}"))["commands"]
        assert len(audited) == 4 and all(ran["audit_event"] is not None for ran in audited), audited

        # Its requests are counted from here on: those of the first write-up, with the same key, came before.
        second_session = _solved(owner, lab, profile_id, rule_id, key, second)
        [given] = _given_to(lab, second_session)
        assert entry_id in [entry["entry_id"] for entry in given]
        assert (second.proposals, second.approvals, second.executions) == (2, 3, 3)
        assert second.proposals < first.proposals and second.model_calls < first.model_calls

        assert _written_up(lab, second_session, 180) == entry_id
        assert _read(lab.admin.get(f"/api/kb/entries/{entry_id}"))["worked_count"] == 2
        assert _resolutions_of(owner, lab.group_id) == [entry_id]
        ready = _read(lab.admin.get("/api/kb/review"))["ready_to_promote"]
        assert entry_id in [entry["id"] for entry in ready]

        sessions = (first_session, second_session)
        _wait(lambda: all(_summary_of(session_id) for session_id in sessions), 150, "the summaries of both sessions")
        for session_id in sessions:
            url = f"/api/kb/entries/{_summary_of(session_id)}"
            for reader in (lab.operator, lab.auditor):
                summary = _read(reader.get(url))
                assert (summary["type"], summary["agent_session"]["id"]) == ("interaction_summary", session_id)
            assert lab.admin.get(url).status_code == 404
    finally:
        owner.delete(f"/api/alert-rules/{rule_id}")


def _container_logs() -> str:
    """What every container of the stack has logged, the relay's and the launcher's too, which _compose leaves out."""
    project = f"label=com.docker.compose.project={_env('MEGOO_SERVICES_PROJECT')}"
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", project], capture_output=True, text=True, timeout=30)
    assert listed.returncode == 0, listed.stderr
    logs = [subprocess.run(["docker", "logs", container], capture_output=True, text=True, timeout=120)
            for container in listed.stdout.split()]
    assert logs and all(log.returncode == 0 for log in logs)
    return "".join(log.stdout + log.stderr for log in logs)


def test_an_acp_agent_searches_first_and_writes_its_resolution(owner, fault_lab):
    # MITA-60 for an ACP agent: nothing is given to it, so its rules tell it to search first. Its write-up runs after
    # the session's end, in a sandbox of its own, with a token that opens only the knowledge base's tools.
    lab = fault_lab
    _forget_resolutions(owner, lab.group_id)
    profile_id, key = _acp_profile(owner, "Stack ACP fault")
    rule_id = _fault_rule(owner, lab.server_id)
    try:
        session_id = _solved(owner, lab, profile_id, rule_id, key)
        calls = _calls_of(session_id)
        assert calls[0][1:] == ["kb_search", "run"]
        assert [tool for _, tool, _ in calls[1:]] == ["run_command", "list_processes", "run_command"]
        assert _given_to(lab, session_id) == []
        turn = _agent_session(lab.operator, session_id)

        entry_id = _written_up(lab, session_id, 240)
        entry = _read(lab.admin.get(f"/api/kb/entries/{entry_id}"))
        assert (entry["type"], entry["state"], entry["worked_count"]) == ("resolution", "unreviewed", 1)
        assert (entry["group_id"], [server["name"] for server in entry["servers"]]) == (lab.group_id, ["fault-lab"])
        versions = _read(lab.admin.get(f"/api/kb/entries/{entry_id}/versions"))
        assert [(version["number"], version["author_type"]) for version in versions] == [(1, "agent")]
        ran = _owner_sql(f"SELECT id FROM executions WHERE tool_call_id IN ({_of_session(session_id)})").split()
        assert len(ran) == 4
        assert sorted(command["execution_id"] for command in entry["commands"]) == sorted(ran)

        # Every call after the session's end is the write-up's: none of them is a proposal.
        after = _calls_of(session_id)
        assert after[:len(calls)] == calls
        assert [call[1:] for call in after[len(calls):]] == [
            ["kb_search", "run"], ["kb_write", "run"], ["resolution_worked", "run"]]
        sandboxes = _owner_sql(
            f"SELECT action FROM audit_log WHERE context->>'agent_session_id' = '{session_id}' "
            "AND action LIKE 'agent_session.sandbox_%' ORDER BY seq"
        ).split()
        assert sandboxes == ["agent_session.sandbox_started", "agent_session.sandbox_ended"] * 2
        _wait(lambda: not _sandboxes_of(session_id), 30, "both sandboxes gone")

        read = _agent_session(lab.operator, session_id)
        [write_up] = read["write_ups"]
        listed = _read(lab.auditor.get("/api/audit/agent-sessions"))["items"]
        [audited] = [item for item in listed if item["id"] == session_id]
        for tokens in ("input_tokens", "output_tokens"):
            assert write_up[tokens] > 0
            assert read[tokens] == turn[tokens] + write_up[tokens]
            assert audited[tokens] == read[tokens]

        made = {
            "relay": relay_tokens.make(_env("RELAY_SESSION_KEY"), UUID(session_id)),
            "write-up": gateway_tokens.make(_env("GATEWAY_SESSION_KEY"), UUID(session_id), "write_up"),
        }
        received, logs = json.dumps(_stub_requests()), _container_logs()
        # Outside the asserts, which would print the tokens.
        for kind, token in made.items():
            asked, logged = token in received, token in logs
            assert not asked, f"the {kind} token in a request to the model stub"
            assert not logged, f"the {kind} token in a container's log"
    finally:
        owner.delete(f"/api/alert-rules/{rule_id}")


def test_no_container_log_holds_a_canary_after_a_code_sign_in_and_a_terminal(owner):
    # The steps of a code are 30 s: the owner fixture's confirmation used one, which is refused a second time.
    _wait(lambda: int(time.time()) // 30 > ENROLMENT["step"], 35, "the next authenticator step", every=1)
    with httpx.Client(base_url=_env("STACK_URL"), timeout=10) as client:
        response = client.post("/api/auth/login", json={"email": OWNER_EMAIL, "password": OWNER_PASSWORD})
        assert response.status_code == 200, response.text
        response = client.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(ENROLMENT["secret"]).now()})
        assert (response.status_code, response.json()) == (200, {"status": "active"}), response.text
    server_id = _terminal_lab(owner, "canary-lab")
    with _open_terminal(owner, server_id) as (socket, opened):
        socket.send(b"echo canary-$((40+4))\n")
        _output_until(socket, "canary-44")
        socket.send(b"exit\n")
        _ended_from(socket)
    opened_key = _compose("exec", "-T", "executor", "python", "-c", OPEN_SSH_KEY)
    opened = opened_key.returncode == 0  # outside the assert, which would print the CompletedProcess and its stdout
    assert opened, opened_key.stderr
    # The canaries of canary.ssh_canaries: the key's base64 body without whitespace, and the bytes it holds as hex.
    lines = [line.strip() for line in opened_key.stdout.splitlines()]
    body = "".join(line for line in lines if line and not line.startswith("-----"))
    canaries = {
        "ssh-key": body.encode(),
        "ssh-key-hex": base64.b64decode(body).hex().encode(),
        "totp-secret": str(ENROLMENT["secret"]).encode(),
    }
    logs = _compose("logs", "--no-color", "--no-log-prefix")
    assert logs.returncode == 0, logs.stderr
    # A key's body wrapped over lines is found too, with the whitespace and escaped line breaks removed.
    flat = "".join(logs.stdout.replace("\\n", "").split())
    # Each test outside the assert: pytest would print both sides of an `in`, the canary and the logs.
    for kind, value in canaries.items():
        for form in _forms(value):
            leaked = form in logs.stdout or form in flat
            assert not leaked, f"a {kind} canary in the containers' logs"


def _openssl_3_or_later() -> bool:
    if shutil.which("openssl") is None:
        return False
    version = subprocess.run(["openssl", "version"], capture_output=True, text=True).stdout
    match = re.match(r"OpenSSL (\d+)\.", version)
    return bool(match) and int(match[1]) >= 3


def test_an_export_verifies_with_sha256sum_and_openssl(owner, tmp_path):
    # The README's own commands, run on a package exported through Caddy: the executor made the key at its start.
    if not _openssl_3_or_later() or shutil.which("sha256sum") is None:
        pytest.skip("needs sha256sum and OpenSSL 3 or later")
    response = owner.post("/api/audit/exports", params={"range": "7d"}, json={"format": "jsonl", "reason": None},
                          timeout=60)
    assert response.status_code == 200, response.text
    package = response.content
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        archive.extractall(tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_bytes())
    response = owner.get("/api/audit/export-key")
    assert response.status_code == 200, response.text
    (tmp_path / "platform-key.pem").write_text(response.json()["public_key_pem"])

    digest = subprocess.run(["sha256sum", "events.jsonl"], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert digest.stdout.split()[0] == manifest["events"]["sha256"]
    verify = ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", "platform-key.pem", "-rawin",
              "-in", "manifest.json", "-sigfile", "manifest.sig"]
    result = subprocess.run(verify, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr

    tampered = bytearray((tmp_path / "manifest.json").read_bytes())
    tampered[10] ^= 0x01
    (tmp_path / "manifest.json").write_bytes(bytes(tampered))
    result = subprocess.run(verify, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode != 0, result.stdout

    response = owner.post("/api/audit/exports/verify", content=package, timeout=60)
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True, response.json()


# Each service of the stack and the ports it may listen on: a probe sandbox tries each one on each address.
PORTS = {
    "caddy": [80],
    "frontend": [3000],
    "backend": [8000],
    "collector": [],
    "logs": [],
    "executor": [8100, 8101],
    "gateway": [8200],
    "agent": [],
    "indexer": [],
    "db": [5432],
    "valkey": [6379],
    "meilisearch": [7700],
    "guacd": [4822],
    "launcher": [8300],
    "relay": [8400],
    "fake-server": [22],
    "fake-desktop": [3389, 5900],
    "sink": [2525, 8080],
    "decision-stub": [8090],
    "embedding-stub": [8092],
    "model-stub": [8091],
    "probe-agent": [],
    "test-agent": [],
    "claude-code-agent-build": [],
}
# What a sandbox reaches: MCP on the gateway's sandbox address, and the relay on its own.
SANDBOX_REACHES = [("gateway", "sandbox", 8200), ("relay", "sandbox", 8400)]
# By the names the stack's services use: none of them is found or answers from a sandbox.
UNREACHABLE_NAMES = [
    ("meilisearch", 7700), ("db", 5432), ("valkey", 6379), ("vault-door", 8101), ("executor-door", 8100),
    ("launcher-door", 8300), ("gateway-core", 8200), ("fake-server", 22),
]
MEGOO_NAMES = {"MEGOO_RELAY_URL", "MEGOO_RELAY_TOKEN", "MEGOO_GATEWAY_URL", "MEGOO_MODEL"}
# Mounts the kernel or Docker make, which hold nothing of the host.
VIRTUAL_MOUNTS = {"overlay", "proc", "sysfs", "tmpfs", "devpts", "mqueue", "cgroup", "cgroup2"}


def _probe(questions: list[dict]) -> list[dict]:
    files = [COMPOSE_FILE, BUILD_FILE, FAKE_SERVER_FILE, FAKE_DESKTOP_FILE, SANDBOXES_FILE, SANDBOX_STACK_FILE]
    return sandbox_probe.ask(_env("MEGOO_SERVICES_PROJECT"), files, uuid4(), questions)


def _docker_json(*args: str) -> list[dict]:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _sandbox_network() -> dict:
    [network] = _docker_json("network", "inspect", f"{_env('MEGOO_SERVICES_PROJECT')}_sandbox")
    return network


def _stack_addresses() -> list[tuple[str, str, str]]:
    """(service, network, IPv4) of each running container of the stack on each of its networks, sandboxes left out."""
    project = _env("MEGOO_SERVICES_PROJECT")
    listed = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}"],
        capture_output=True, text=True, timeout=30,
    )
    assert listed.returncode == 0, listed.stderr
    addresses = []
    for container in _docker_json("inspect", *listed.stdout.split()):
        labels = container["Config"]["Labels"]
        if "megooitadmin.sandbox" in labels:
            continue
        service = labels["com.docker.compose.service"]
        for name, network in container["NetworkSettings"]["Networks"].items():
            if network["IPAddress"]:
                addresses.append((service, name.removeprefix(f"{project}_"), network["IPAddress"]))
    return addresses


def _host_addresses() -> list[str]:
    """Every IPv4 address of the Docker host, where these checks run, loopback left out."""
    result = subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    addresses = [a["local"] for link in json.loads(result.stdout) for a in link.get("addr_info", [])]
    return [address for address in addresses if not ipaddress.ip_address(address).is_loopback]


def test_the_docker_engine_is_28_or_newer():
    # From 28 on, a bridge's gateway_mode_ipv4 isolated leaves the sandbox network without an address on the host.
    result = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True,
                            timeout=30)
    assert result.returncode == 0, result.stderr
    assert int(result.stdout.strip().split(".")[0]) >= 28, result.stdout


def test_the_running_sandbox_network_is_internal_and_has_no_address_on_the_host():
    network = _sandbox_network()
    assert network["Internal"] is True
    assert network["Options"].get("com.docker.network.bridge.gateway_mode_ipv4") == "isolated"
    # Isolated, Docker records no gateway and gives the bridge no address: no address of the host is in the subnet.
    [config] = network["IPAM"]["Config"]
    subnet = ipaddress.ip_network(config["Subnet"])
    assert [address for address in _host_addresses() if ipaddress.ip_address(address) in subnet] == []
    if config.get("Gateway"):
        with socket.socket() as listener, pytest.raises(OSError):
            listener.bind((config["Gateway"], 0))


def test_a_probe_sandbox_cannot_reach_any_container_of_the_stack():
    addresses = _stack_addresses()
    undeclared = sorted({service for service, _, _ in addresses} - PORTS.keys())
    assert not undeclared, f"declare the ports of {undeclared} in PORTS"
    targets = [(service, network, ip, port) for service, network, ip in addresses for port in PORTS[service]]
    answers = _probe([{"op": "connect", "host": ip, "port": port} for _, _, ip, port in targets])
    reached = sorted((service, network, port) for (service, network, _, port), a in zip(targets, answers) if a["ok"])
    assert reached == SANDBOX_REACHES
    answers = _probe([{"op": "connect", "host": host, "port": port} for host, port in UNREACHABLE_NAMES])
    assert [name for name, answer in zip(UNREACHABLE_NAMES, answers) if answer["ok"]] == []


def test_a_probe_sandbox_cannot_reach_the_internet_the_model_stub_or_the_host():
    # The sandbox network has no gateway address (see above): the host is tried on every address it has, at a port this
    # test listens on everywhere and at 22.
    [config] = _sandbox_network()["IPAM"]["Config"]
    hosts = sorted(set(_host_addresses()) | ({config["Gateway"]} if config.get("Gateway") else set()))
    assert hosts
    listener = socket.socket()
    try:
        listener.bind(("0.0.0.0", 0))
        listener.listen()
        port = listener.getsockname()[1]
        targets = [("1.1.1.1", 443), ("model-stub", 8091)] + [(host, p) for host in hosts for p in (port, 22)]
        *connects, resolved = _probe(
            [{"op": "connect", "host": host, "port": p} for host, p in targets]
            + [{"op": "resolve", "name": "example.com"}]
        )
    finally:
        listener.close()
    assert [target for target, answer in zip(targets, connects) if answer["ok"]] == []
    assert not resolved["ok"] or resolved["addresses"] == [], resolved


def test_a_probe_sandbox_reaches_the_gateway_and_the_relay():
    json_type = {"Content-Type": "application/json"}
    questions = [
        {"op": "http", "method": "POST", "url": "http://gateway-sandbox:8200/mcp", "headers": json_type, "body": "{}"},
        {"op": "http", "method": "GET", "url": "http://model-relay:8400/health"},
        {"op": "http", "method": "POST", "url": "http://model-relay:8400/chat/completions", "headers": json_type,
         "body": "{}"},
    ]
    answers = _probe(questions)
    assert [(answer["ok"], answer["status"]) for answer in answers] == [(True, 401), (True, 200), (True, 401)]
    assert json.loads(answers[2]["body"]) == {"error": "invalid_token"}


def test_inside_a_probe_sandbox_nothing_of_the_host_is_there():
    questions = [
        {"op": "whoami"},
        {"op": "files", "path": "/workspace"},
        {"op": "write", "path": "/workspace/probe"},
        {"op": "write", "path": "/probe"},
        {"op": "write", "path": "/tmp/probe"},
        {"op": "files", "path": "/var/run"},
        {"op": "mounts"},
        {"op": "env"},
    ]
    who, workspace, in_workspace, in_root, in_tmp, run, mounts, env = _probe(questions)
    assert (who["uid"], who["gid"]) == (65534, 65534)
    assert (workspace["ok"], workspace["names"]) == (True, [])
    assert (in_workspace["ok"], in_root["ok"], in_tmp["ok"]) == (True, False, True)
    assert "docker.sock" not in run["names"]
    points = [mount["point"] for mount in mounts["mounts"]]
    assert not [point for point in points if "docker.sock" in point]
    bound = {mount["point"]: mount for mount in mounts["mounts"] if mount["type"] not in VIRTUAL_MOUNTS}
    # Docker's own files, and its init (the sandbox's Init: true), read-only.
    assert sorted(bound) == ["/etc/hostname", "/etc/hosts", "/etc/resolv.conf", "/usr/sbin/docker-init"], mounts
    assert bound["/usr/sbin/docker-init"]["options"].split(",")[0] == "ro", bound
    [image] = _docker_json("image", "inspect", f"megooitadmin-probe-agent:{_env('MEGOO_SERVICES_PROJECT')}")
    image_names = {variable.split("=", 1)[0] for variable in image["Config"]["Env"] or []}
    assert sorted(env["names"]) == sorted(image_names | {"PATH", "HOSTNAME", "HOME"} | MEGOO_NAMES)


def test_the_worker_has_no_docker_socket():
    worker = _running("agent")
    assert not [mount for mount in worker["Mounts"] if "docker.sock" in mount.get("Source", "")
                or "docker.sock" in mount.get("Destination", "")]
    assert _compose("exec", "-T", "agent", "test", "-e", DOCKER_SOCKET).returncode != 0


def test_after_sign_out_pages_redirect_to_login(owner):
    # Last in the file: it ends the session the `owner` fixture holds.
    response = owner.post("/api/auth/logout")
    assert response.status_code == 200, response.text
    response = owner.get("/")
    assert response.status_code == 307
    assert response.headers["location"].endswith("/login")
