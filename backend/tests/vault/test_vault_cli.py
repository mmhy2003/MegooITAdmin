"""`python -m app.vault.cli init-key`: as megooitadmin_executor, makes the master key's file once and registers its
public half, then confirms the two match on every later run. It never makes a new key when one is registered."""

import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]


def _init_key(path: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {**(os.environ if env is None else env), "VAULT_MASTER_KEY_FILE": str(path)}
    return subprocess.run(
        [sys.executable, "-m", "app.vault.cli", "init-key"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_init_key_creates_then_confirms(clean_vault, tmp_path):
    path = tmp_path / "vault" / "master.key"
    first = _init_key(path)
    assert first.returncode == 0, first.stderr
    assert "Created the vault's master key in" in first.stdout
    assert str(path) in first.stdout
    assert path.exists()
    second = _init_key(path)
    assert second.returncode == 0, second.stderr
    assert "matches the registered one" in second.stdout


def test_init_key_without_the_file_but_with_a_key_exits_1(clean_vault, tmp_path):
    path = tmp_path / "vault" / "master.key"
    assert _init_key(path).returncode == 0
    path.unlink()
    result = _init_key(path)
    assert result.returncode == 1
    assert "Restore" in result.stderr
    assert not path.exists()


def test_init_key_without_the_executor_url_exits_1(tmp_path):
    path = tmp_path / "vault" / "master.key"
    env = {name: value for name, value in os.environ.items() if name != "DATABASE_EXECUTOR_URL"}
    result = _init_key(path, env)
    assert result.returncode == 1
    assert "DATABASE_EXECUTOR_URL is not set: init-key runs as megooitadmin_executor." in result.stderr
    assert not path.exists()


def test_init_key_never_prints_the_url(clean_vault, tmp_path):
    path = tmp_path / "vault" / "master.key"
    for result in (_init_key(path), _init_key(path)):
        assert result.returncode == 0, result.stderr
        assert "@localhost" not in result.stdout
        assert "@localhost" not in result.stderr
