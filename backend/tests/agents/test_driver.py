"""The AgentDriver interface: a backend's name gives its driver, and an unknown backend none. Choosing a driver loads no
model library and no ACP SDK, so the worker starts without either until it runs a turn that needs one."""

import importlib.metadata
import subprocess
import sys
from pathlib import Path
from typing import get_args

import app.agents.driver as driver_module
import app.agents.model_client as model_client
from app.agents.driver import (
    AgentSaid,
    AgentWriting,
    SandboxEnded,
    SandboxStarted,
    ToolAnswered,
    TurnEnded,
    TurnEvent,
    driver_for,
)
from app.core.config import Settings

BACKEND = Path(__file__).resolve().parents[2]


def test_litellm_has_a_driver():
    driver = driver_for("litellm", Settings(), None)

    assert callable(driver.run_turn)


def test_acp_has_a_driver():
    from app.agents.acp_driver import AcpDriver

    assert isinstance(driver_for("acp", Settings(), None), AcpDriver)


def test_an_unknown_backend_has_none():
    assert driver_for("other", Settings(), None) is None


def test_the_interface_does_not_load_litellm_or_acp():
    code = "import app.agents.driver, sys; assert 'litellm' not in sys.modules; assert 'acp' not in sys.modules"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_a_turn_event_may_be_a_piece_of_the_answer_being_written():
    assert set(get_args(TurnEvent)) == {AgentWriting, AgentSaid, ToolAnswered, TurnEnded, SandboxStarted, SandboxEnded}


def test_tool_call_asked_lives_in_the_interface():
    assert model_client.ToolCallAsked is driver_module.ToolCallAsked


def test_the_acp_sdk_is_installed():
    assert importlib.metadata.version("agent-client-protocol")
