"""python -m app.launcher: before it serves its door the launcher checks its token, reaches Docker, and finds the
sandbox network internal and without an address on the host; only then does it sweep the sandboxes a previous start
left. A failed check exits with status 1 and says why, and the process loads nothing of the database or the vault."""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from gateway_helpers import running
from launcher_helpers import FakeRuntime, launcher_settings

from app.launcher import __main__ as process
from app.launcher import health
from app.launcher.door import create_app
from app.launcher.runtime import DockerUnavailable, NetworkFacts
from app.launcher.startup import prepare

BACKEND = Path(__file__).resolve().parents[2]
NETWORK = "megooitadmin_sandbox"


def _runtime(**change) -> FakeRuntime:
    runtime = FakeRuntime()
    for field, value in change.items():
        setattr(runtime, field, value)
    return runtime


async def test_prepare_returns_the_project_and_the_network_and_sweeps_once():
    runtime = _runtime(running=2)

    assert await prepare(launcher_settings(), runtime) == ("megooitadmin", NETWORK)
    assert runtime.swept == ["megooitadmin"]


async def test_a_short_token_is_refused_by_its_name_and_never_shown():
    runtime = _runtime()

    with pytest.raises(RuntimeError) as refused:
        await prepare(launcher_settings().model_copy(update={"launcher_token": "short-token0"}), runtime)
    assert "LAUNCHER_TOKEN" in str(refused.value)
    assert "short-token0" not in str(refused.value)
    assert runtime.swept == []


async def test_an_unset_token_starts_with_the_door_shut(caplog):
    runtime = _runtime()

    settings = launcher_settings().model_copy(update={"launcher_token": None})

    assert await prepare(settings, runtime) == ("megooitadmin", NETWORK)
    assert "LAUNCHER_TOKEN" in caplog.text


async def test_docker_out_of_reach_names_the_socket_setting():
    runtime = _runtime()

    async def engine_version() -> str:
        raise DockerUnavailable("no socket")

    runtime.engine_version = engine_version

    with pytest.raises(RuntimeError, match="DOCKER_SOCKET"):
        await prepare(launcher_settings(), runtime)
    assert runtime.swept == []


@pytest.mark.parametrize(
    ("facts", "words"),
    [
        (None, "The network sandbox of project megooitadmin does not exist"),
        (NetworkFacts(name=NETWORK, internal=False, isolated=True), f"The network {NETWORK} must be internal"),
        (NetworkFacts(name=NETWORK, internal=True, isolated=False), "Docker Engine 28 or newer (this one is 27.5.1)"),
    ],
    ids=["missing", "not-internal", "not-isolated"],
)
async def test_a_network_sandboxes_could_leave_is_refused_and_nothing_is_swept(facts, words):
    runtime = _runtime(network_facts=facts, version="27.5.1")

    with pytest.raises(RuntimeError) as refused:
        await prepare(launcher_settings(), runtime)
    assert words in str(refused.value)
    assert runtime.swept == []


def test_the_process_exits_1_with_the_message(monkeypatch, capsys):
    runtime = _runtime(network_facts=NetworkFacts(name=NETWORK, internal=True, isolated=False))
    monkeypatch.setattr(process, "get_launcher_settings", launcher_settings)
    monkeypatch.setattr(process, "DockerRuntime", lambda url: runtime)

    with pytest.raises(SystemExit) as stopped:
        process.main()
    assert stopped.value.code == 1
    assert f"The network {NETWORK} has an address on the Docker host" in capsys.readouterr().err
    assert runtime.swept == []
    assert runtime.closed


def test_the_process_makes_its_docker_client_inside_the_event_loop(monkeypatch, capsys):
    # aiodocker's client opens an aiohttp connector, which needs a running loop.
    runtime = _runtime(network_facts=NetworkFacts(name=NETWORK, internal=True, isolated=False))
    urls = []

    def docker_runtime(url):
        asyncio.get_running_loop()
        urls.append(url)
        return runtime

    monkeypatch.setattr(process, "get_launcher_settings", launcher_settings)
    monkeypatch.setattr(process, "DockerRuntime", docker_runtime)

    with pytest.raises(SystemExit):
        process.main()
    assert urls == ["unix:///var/run/docker.sock"]
    assert "no running event loop" not in capsys.readouterr().err
    assert runtime.closed


def test_the_process_serves_its_door_on_its_alias_and_sweeps_when_it_stops(monkeypatch):
    runtime = _runtime()
    names = []
    served = []

    def gethostbyname(name):
        names.append(name)
        return "127.0.0.1"

    async def serve_all(servers, message):
        served.extend(servers)
        assert runtime.swept == ["megooitadmin"]
        raise RuntimeError(message)

    monkeypatch.setattr(process, "get_launcher_settings", launcher_settings)
    monkeypatch.setattr(process, "DockerRuntime", lambda url: runtime)
    monkeypatch.setattr(process.socket, "gethostbyname", gethostbyname)
    monkeypatch.setattr(process, "serve_all", serve_all)

    with pytest.raises(SystemExit):
        process.main()

    assert names == ["launcher-door"]
    [server] = served
    assert (server.config.host, server.config.port) == ("127.0.0.1", 8300)
    assert server.config.proxy_headers is False
    assert server.config.timeout_graceful_shutdown == 20
    assert runtime.swept == ["megooitadmin", "megooitadmin"]
    assert runtime.closed


async def test_the_healthcheck_asks_the_door_on_its_alias(monkeypatch):
    monkeypatch.setattr(health.socket, "gethostbyname", lambda name: "127.0.0.1")
    async with running(create_app(launcher_settings(), FakeRuntime(), "megooitadmin", NETWORK)) as url:
        port = int(url.rsplit(":", 1)[1])
        monkeypatch.setattr(health, "get_launcher_settings", lambda: launcher_settings(launcher_port=port))
        assert await asyncio.to_thread(health.main) == 0
    assert await asyncio.to_thread(health.main) == 1


def test_the_launcher_process_imports_no_database_module():
    code = (
        "import sys\n"
        "import app.launcher.__main__\n"
        "loaded = [m for m in sys.modules if m == 'sqlalchemy' or m.startswith(('sqlalchemy.', 'app.core.db',"
        " 'app.vault'))]\n"
        "print(','.join(loaded))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
