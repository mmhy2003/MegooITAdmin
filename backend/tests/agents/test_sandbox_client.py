"""The worker's sandbox client and python -m app.agents.sandbox_check against the launcher's door with a fake runtime:
bytes go both ways, stderr and the exit come back as frames, and every way of not getting a sandbox is a refusal with
its reason."""

import io
import socket
import uuid

import pytest
from gateway_helpers import running
from launcher_helpers import TOKEN, FakeRuntime, launcher_settings

from app.agents import sandbox_check
from app.agents.sandbox_client import Exited, SandboxRefused, Stderr, Stdout, open_sandbox
from app.core.config import Settings
from app.launcher.door import create_app
from app.relay import tokens

RELAY_KEY = "r" * 32


def _settings(url: str | None, **change) -> Settings:
    launcher_url = url.replace("http://", "ws://", 1) if url else None
    values = {"launcher_url": launcher_url, "launcher_token": TOKEN, "relay_session_key": RELAY_KEY} | change
    return Settings().model_copy(update=values)


def _app(runtime: FakeRuntime):
    return create_app(launcher_settings(), runtime, "megooitadmin", "megooitadmin_sandbox")


async def _frames(sandbox) -> list:
    frames = []
    while True:
        frame = await sandbox.read()
        frames.append(frame)
        if isinstance(frame, Exited):
            return frames


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_a_sandbox_takes_stdin_and_gives_stdout_stderr_and_its_exit():
    runtime = FakeRuntime()
    session_id = uuid.uuid4()
    async with (
        running(_app(runtime)) as url,
        open_sandbox(_settings(url), "probe", session_id, "megoo-model") as sandbox,
    ):
        await sandbox.write(b"hi\nexit\n")
        assert await _frames(sandbox) == [Stderr("warn\n"), Stdout(b"hi\n"), Exited(0)]
        with pytest.raises(EOFError):
            await sandbox.read()
    [(_, config)] = runtime.started
    [relay_token] = [env.split("=", 1)[1] for env in config["Env"] if env.startswith("MEGOO_RELAY_TOKEN=")]
    assert tokens.session_of(RELAY_KEY, relay_token) == session_id
    assert "MEGOO_MODEL=megoo-model" in config["Env"]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"launcher_url": None}, id="no launcher URL"),
        pytest.param({"relay_session_key": None}, id="no relay key"),
        pytest.param({"relay_session_key": "r" * 31}, id="short relay key"),
    ],
)
async def test_without_a_launcher_url_or_a_relay_key_sandboxes_are_off(change):
    runtime = FakeRuntime()
    async with running(_app(runtime)) as url:
        with pytest.raises(SandboxRefused) as refused:
            async with open_sandbox(_settings(url, **change), "probe", uuid.uuid4(), "megoo-model"):
                pass
    assert refused.value.reason == "sandboxes_off"
    assert runtime.started == []


async def test_a_wrong_launcher_token_is_launcher_refused():
    async with running(_app(FakeRuntime())) as url:
        with pytest.raises(SandboxRefused) as refused:
            wrong = _settings(url, launcher_token="wrong-" + "w" * 30)
            async with open_sandbox(wrong, "probe", uuid.uuid4(), "megoo-model"):
                pass
    assert refused.value.reason == "launcher_refused"


async def test_a_closed_port_is_launcher_unavailable():
    settings = _settings(f"http://127.0.0.1:{_closed_port()}")
    with pytest.raises(SandboxRefused) as refused:
        async with open_sandbox(settings, "probe", uuid.uuid4(), "megoo-model"):
            pass
    assert refused.value.reason == "launcher_unavailable"


async def test_the_launchers_own_refusal_gives_its_reason():
    runtime = FakeRuntime()
    async with running(_app(runtime)) as url:
        with pytest.raises(SandboxRefused) as refused:
            async with open_sandbox(_settings(url), "nobody", uuid.uuid4(), "megoo-model"):
                pass
    assert refused.value.reason == "unknown_agent"
    assert runtime.started == []


async def test_check_copies_stdin_in_and_stdout_out_and_returns_the_exit_code():
    stdout, stderr = io.BytesIO(), io.StringIO()
    async with running(_app(FakeRuntime())) as url:
        status = await sandbox_check.check(
            _settings(url), uuid.uuid4(), "probe", io.BytesIO(b'{"a":1}\nexit\n'), stdout, stderr
        )
    assert status == 0
    assert stdout.getvalue() == b'{"a":1}\n'
    assert stderr.getvalue() == "warn\n"


async def test_check_returns_2_on_a_refusal():
    stdout, stderr = io.BytesIO(), io.StringIO()
    async with running(_app(FakeRuntime())) as url:
        status = await sandbox_check.check(
            _settings(url), uuid.uuid4(), "nobody", io.BytesIO(b"exit\n"), stdout, stderr
        )
    assert status == 2
    assert stdout.getvalue() == b""
    assert stderr.getvalue() == "refused unknown_agent\n"
