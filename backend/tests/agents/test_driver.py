"""The AgentDriver interface: a backend's name gives its driver, and an unknown backend none. Choosing a driver loads no
model library, so the worker starts without litellm until it runs a LiteLLM turn."""

import subprocess
import sys
from pathlib import Path
from typing import get_args

from app.agents.driver import AgentSaid, AgentWriting, ToolAnswered, TurnEnded, TurnEvent, driver_for

BACKEND = Path(__file__).resolve().parents[2]


def test_litellm_has_a_driver():
    driver = driver_for("litellm")

    assert callable(driver.run_turn)


def test_acp_has_none_yet():
    assert driver_for("acp") is None


def test_the_interface_does_not_load_litellm():
    code = "import app.agents.driver, sys; assert 'litellm' not in sys.modules"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_a_turn_event_may_be_a_piece_of_the_answer_being_written():
    assert set(get_args(TurnEvent)) == {AgentWriting, AgentSaid, ToolAnswered, TurnEnded}
