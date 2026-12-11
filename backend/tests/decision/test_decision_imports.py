"""Only the model clients import litellm: starting the collector, the logs worker or the executor never loads it, nor do
the gateway's and the agent worker's healthchecks, which must answer within the healthcheck's 5 seconds."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "module",
    [
        "app.collector.__main__",
        "app.logs.worker.__main__",
        "app.executor.__main__",
        "app.gateway.health",
        "app.agents.worker.health",
    ],
)
def test_the_service_does_not_load_litellm(module):
    code = f"import {module}, sys; assert 'litellm' not in sys.modules"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_only_the_quiet_module_imports_litellm():
    """Every model client takes litellm from app.core.litellm_quiet, so none of them loads it without its quiet set-up."""
    importing = sorted(
        str(path.relative_to(BACKEND))
        for path in (BACKEND / "app").rglob("*.py")
        if re.search(r"^\s*(import litellm|from litellm)\b", path.read_text(), re.MULTILINE)
    )
    assert importing == ["app/core/litellm_quiet.py"]
