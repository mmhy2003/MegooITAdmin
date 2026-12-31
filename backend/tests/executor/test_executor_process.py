"""The executor's process: it serves the execution door and the vault door side by side, finds its vault address from
its alias, refuses to start with a bad vault token, and is healthy only while both doors answer."""

import asyncio
import urllib.error

import pytest

from app.core.config import get_settings
from app.core.serve import serve_all
from app.executor import __main__ as process
from app.executor import health
from app.executor.main import vault_address
from app.executor.vault_auth import CALLERS


def test_vault_address_resolves_the_alias(monkeypatch: pytest.MonkeyPatch):
    asked = []

    def resolve(host: str) -> str:
        asked.append(host)
        return "172.30.0.5"

    monkeypatch.setattr("app.executor.main.socket.gethostbyname", resolve)
    assert vault_address("vault-door") == "172.30.0.5"
    assert asked == ["vault-door"]


class _Answer:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


@pytest.mark.parametrize("down", [None, "10.0.1.2:8100", "10.0.2.3:8101"])
def test_health_needs_both_doors(monkeypatch: pytest.MonkeyPatch, down):
    monkeypatch.setattr(health, "exec_address", lambda url: "10.0.1.2")
    monkeypatch.setattr(health, "vault_address", lambda host: "10.0.2.3")
    asked = []

    def urlopen(url: str, timeout: float):
        asked.append(url)
        if down and f"//{down}/" in url:
            raise urllib.error.URLError("refused")
        return _Answer()

    monkeypatch.setattr(health.urllib.request, "urlopen", urlopen)
    assert health.main() == (1 if down else 0)
    if down is None:
        assert sorted(asked) == ["http://10.0.1.2:8100/internal/health", "http://10.0.2.3:8101/internal/health"]


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"vault_token_logs": "s" * 31}, "VAULT_TOKEN_LOGS must be set, at least 32 characters"),
        ({"vault_token_gateway": None}, "VAULT_TOKEN_GATEWAY must be set, at least 32 characters"),
        ({"vault_token_gateway": "s" * 31}, "VAULT_TOKEN_GATEWAY must be set, at least 32 characters"),
        (
            {"vault_token_gateway": "collector-" + "t" * 32},
            "VAULT_TOKEN_COLLECTOR and VAULT_TOKEN_GATEWAY must be different",
        ),
        ({"vault_token_agent": None}, "VAULT_TOKEN_AGENT must be set, at least 32 characters"),
        ({"vault_token_agent": "s" * 31}, "VAULT_TOKEN_AGENT must be set, at least 32 characters"),
        (
            {"vault_token_agent": "backend-" + "t" * 32},
            "VAULT_TOKEN_BACKEND and VAULT_TOKEN_AGENT must be different",
        ),
        ({"vault_token_indexer": None}, "VAULT_TOKEN_INDEXER must be set, at least 32 characters"),
    ],
    ids=[
        "short-logs",
        "no-gateway",
        "short-gateway",
        "gateway-equal-to-collector",
        "no-agent",
        "short-agent",
        "agent-equal-to-backend",
        "no-indexer",
    ],
)
def test_main_exits_1_on_a_bad_vault_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: dict[str, str | None], message: str
):
    tokens = {f"vault_token_{caller}": f"{caller}-" + "t" * 32 for caller in CALLERS}
    settings = get_settings().model_copy(update={**tokens, **bad})
    monkeypatch.setattr(process, "get_settings", lambda: settings)
    started = []

    async def start() -> None:
        started.append(True)

    monkeypatch.setattr(process, "_start", start)
    with pytest.raises(SystemExit) as stopped:
        process.main()
    assert stopped.value.code == 1
    assert started == []
    err = capsys.readouterr().err
    assert message in err
    for value in bad.values():
        if value:
            assert value not in err


class _FakeServer:
    """A uvicorn.Server stand-in: serve() runs until should_exit is set, or ends at once when `ends` is set."""

    def __init__(self, ends: bool = False) -> None:
        self.should_exit = False
        self.ends = ends
        self.stopped = False

    async def serve(self) -> None:
        while not (self.ends or self.should_exit):
            await asyncio.sleep(0.01)
        self.stopped = True


async def test_when_one_door_stops_the_other_stops_and_the_start_fails():
    execution, vault = _FakeServer(), _FakeServer(ends=True)
    with pytest.raises(RuntimeError, match="^A door stopped.$"):
        await asyncio.wait_for(serve_all([execution, vault], "A door stopped."), timeout=5)
    assert execution.should_exit and execution.stopped
