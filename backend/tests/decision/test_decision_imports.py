"""Only the client imports litellm: starting the collector, the logs worker or the executor never loads it, nor does
the gateway's healthcheck, which must answer within the healthcheck's 5 seconds."""

import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "module", ["app.collector.__main__", "app.logs.worker.__main__", "app.executor.__main__", "app.gateway.health"]
)
def test_the_service_does_not_load_litellm(module):
    code = f"import {module}, sys; assert 'litellm' not in sys.modules"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
