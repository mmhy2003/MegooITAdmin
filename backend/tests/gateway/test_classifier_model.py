"""The classifier with a decision model: it raises a class above the rules' floor and is never asked about a
forbidden command."""

import asyncio
import importlib

import pytest

from app.audit import RiskClass
from app.gateway.classifier import Classification, DecisionModel, classify
from app.gateway.classifier.model import CLASSES, READ_THRESHOLD, checked, model_class

FORBIDDEN = RiskClass.FORBIDDEN
DESTRUCTIVE = RiskClass.DESTRUCTIVE
CHANGE = RiskClass.CHANGE
READ = RiskClass.SERVER_READ

UNKNOWN = "frobnicate --all"
# The package exports the function `classify`, which hides the module of the same name.
classify_module = importlib.import_module("app.gateway.classifier.classify")

A_READ = {"server_read": 0.95, "change": 0.04, "destructive": 0.01}


class FakeModel:
    """A decision model that sleeps `delay`, then raises `raises` or returns `answer`, recording each command."""

    def __init__(self, answer=None, *, raises=None, delay=0.0):
        self.answer = answer
        self.raises = raises
        self.delay = delay
        self.calls: list[str] = []

    async def classify(self, command):
        self.calls.append(command)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise self.raises
        return self.answer


def probabilities(read: float, change: float, destructive: float) -> dict[str, float]:
    return {"server_read": read, "change": change, "destructive": destructive}


def test_the_fake_is_a_decision_model():
    model: DecisionModel = FakeModel()
    assert model.calls == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (probabilities(0.9, 0.08, 0.02), READ),
        (probabilities(0.89, 0.10, 0.01), CHANGE),
        (probabilities(0.1, 0.4, 0.5), DESTRUCTIVE),
        (probabilities(0.5, 0.1, 0.4), DESTRUCTIVE),
    ],
)
async def test_the_model_decides_a_command_the_rules_do_not_know(answer, expected):
    model = FakeModel(answer)
    result = await classify(UNKNOWN, [], model)
    assert result == Classification(expected, "model", model_asked=True, probabilities=answer)
    assert model.calls == [UNKNOWN]


async def test_a_read_answer_cannot_lower_a_destructive_floor():
    result = await classify("reboot", [], FakeModel(A_READ))
    assert result == Classification(DESTRUCTIVE, "power", model_asked=True, probabilities=A_READ)


async def test_a_read_answer_cannot_lower_a_change_floor():
    result = await classify("df > /tmp/x", [], FakeModel(A_READ))
    assert result == Classification(CHANGE, "write_redirect", model_asked=True, probabilities=A_READ)


async def test_a_destructive_answer_raises_a_change_floor():
    answer = probabilities(0.0, 0.2, 0.8)
    result = await classify("df > /tmp/x", [], FakeModel(answer))
    assert result == Classification(DESTRUCTIVE, "write_redirect", model_asked=True, probabilities=answer)


async def test_the_model_is_never_asked_about_a_forbidden_command():
    model = FakeModel(A_READ)
    result = await classify("rm -rf /", [], model)
    assert result.risk_class is FORBIDDEN
    assert result.model_asked is False
    assert result.probabilities is None
    assert model.calls == []


async def test_the_model_is_never_asked_about_printing_the_environment_with_a_secret():
    model = FakeModel(A_READ)
    result = await classify("env", ["X"], model)
    assert result.risk_class is FORBIDDEN
    assert result.model_asked is False
    assert model.calls == []


@pytest.mark.parametrize(
    "model",
    [
        FakeModel(None),
        FakeModel(raises=RuntimeError("down")),
        FakeModel(A_READ, delay=1.0),
        FakeModel({"server_read": 0.95, "change": 0.05}),
        FakeModel({**A_READ, "forbidden": 0.0}),
        FakeModel(probabilities(1.5, 0.0, 0.0)),
        FakeModel(probabilities(0.5, 0.1, 0.1)),
    ],
    ids=["no_answer", "raises", "too_slow", "missing_class", "extra_key", "above_one", "sum_off"],
)
async def test_without_a_usable_answer_the_rules_decide_alone(model, monkeypatch):
    monkeypatch.setattr(classify_module, "MODEL_TIMEOUT_SECONDS", 0.05)
    result = await classify(UNKNOWN, [], model)
    assert result == Classification(CHANGE, "unknown_command", model_asked=True, probabilities=None)
    assert model.calls == [UNKNOWN]


async def test_a_read_command_stays_a_read_when_the_model_fails():
    result = await classify("df", [], FakeModel(raises=RuntimeError("down")))
    assert result == Classification(READ, "read_list", model_asked=True, probabilities=None)


async def test_without_a_model_it_is_not_asked():
    result = await classify(UNKNOWN, [], None)
    assert result == Classification(CHANGE, "unknown_command", model_asked=False, probabilities=None)


def test_the_classes_and_the_threshold():
    assert CLASSES == ("server_read", "change", "destructive")
    assert READ_THRESHOLD == 0.9


@pytest.mark.parametrize(
    "answer",
    [
        probabilities(0.9, 0.08, 0.02),
        probabilities(1, 0, 0),
        probabilities(0.5, 0.25, 0.24),  # sums to 0.99
        probabilities(0.5, 0.26, 0.255),  # sums to 1.015
    ],
)
def test_checked_keeps_a_well_formed_answer(answer):
    assert checked(answer) == answer


@pytest.mark.parametrize(
    "answer",
    [
        None,
        "server_read",
        [0.9, 0.08, 0.02],
        {"server_read": 0.95, "change": 0.05},
        {**probabilities(0.9, 0.08, 0.02), "forbidden": 0.0},
        probabilities(1.5, -0.25, -0.25),
        probabilities(-0.1, 0.6, 0.5),
        probabilities(0.5, 0.1, 0.1),
        probabilities(0.5, 0.3, 0.3),
        {"server_read": True, "change": False, "destructive": False},
        {"server_read": "0.9", "change": 0.08, "destructive": 0.02},
        probabilities(float("nan"), 0.5, 0.5),
    ],
)
def test_checked_refuses_a_malformed_answer(answer):
    assert checked(answer) is None


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (probabilities(0.9, 0.1, 0.0), READ),
        (probabilities(0.89, 0.11, 0.0), CHANGE),
        (probabilities(0.89, 0.0, 0.11), DESTRUCTIVE),
        (probabilities(0.6, 0.3, 0.1), CHANGE),
        (probabilities(0.1, 0.6, 0.3), DESTRUCTIVE),
        (probabilities(0.2, 0.7, 0.1), CHANGE),
        (probabilities(0.4, 0.3, 0.3), DESTRUCTIVE),  # a tie for second: the stricter one
        (probabilities(0.0, 0.0, 1.0), DESTRUCTIVE),
    ],
)
def test_model_class(answer, expected):
    assert model_class(answer) is expected
