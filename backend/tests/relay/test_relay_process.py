"""python -m app.relay: the relay refuses to start without a key long enough, and serves on its sandbox address
only."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from relay_helpers import KEY

from app.core.config import get_settings
from app.relay import __main__ as process

BACKEND = Path(__file__).resolve().parents[2]


def test_the_process_refuses_a_short_key_without_printing_it():
    env = {**os.environ, "RELAY_SESSION_KEY": "short-key0"}
    result = subprocess.run(
        [sys.executable, "-m", "app.relay"], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 1
    assert "RELAY_SESSION_KEY" in result.stderr
    assert "short-key0" not in result.stdout + result.stderr


def test_the_process_listens_only_on_the_alias_address(monkeypatch):
    aliases = []
    served = []

    def address_of(alias):
        aliases.append(alias)
        return "127.0.0.1"

    async def serve_all(servers, message):
        served.extend(servers)

    settings = get_settings().model_copy(update={"relay_session_key": KEY})
    monkeypatch.setattr(process, "get_settings", lambda: settings)
    monkeypatch.setattr(process, "address_of", address_of)
    monkeypatch.setattr(process, "serve_all", serve_all)

    process.main()

    assert aliases == ["model-relay"]
    [server] = served
    assert (server.config.host, server.config.port) == ("127.0.0.1", 8400)
    assert server.config.proxy_headers is False


def test_a_failed_start_exits_with_one(monkeypatch):
    def address_of(alias):
        raise OSError("model-relay does not resolve")

    settings = get_settings().model_copy(update={"relay_session_key": KEY})
    monkeypatch.setattr(process, "get_settings", lambda: settings)
    monkeypatch.setattr(process, "address_of", address_of)

    with pytest.raises(SystemExit) as stopped:
        process.main()
    assert stopped.value.code == 1
