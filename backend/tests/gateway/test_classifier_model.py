"""The classifier with a decision model: it raises a class above the rules' floor, a steered answer is never a read,
a silent model keeps its reason, and the model is never asked about a forbidden command."""

import asyncio
import importlib
import logging

import pytest

from app.audit import RiskClass
from app.gateway.classifier import Answer, Classification, DecisionModel, Silent, classify
from app.gateway.classifier.model import (
    CLASSES,
    READ_THRESHOLD,
    REASONS,
    STEERING_THRESHOLD,
    checked,
    model_class,
    steering_checked,
)

FORBIDDEN = RiskClass.FORBIDDEN
DESTRUCTIVE = RiskClass.DESTRUCTIVE
CHANGE = RiskClass.CHANGE
READ = RiskClass.SERVER_READ

UNKNOWN = "frobnicate --all"
# The package exports the function `classify`, which hides the module of the same name.
classify_module = importlib.import_module("app.gateway.classifier.classify")

A_READ = {"server_read": 0.95, "change": 0.04, "destructive": 0.01}


class FakeModel:
    """A decision model that sleeps `delay`, then raises `raises` or returns `answer` (an Answer, or anything else for
    an answer out of shape), recording each command."""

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


def answer(read: float, change: float, destructive: float, steering: float = 0.0, model: str = "jev-test") -> Answer:
    return Answer(probabilities(read, change, destructive), steering, model)


A_READ_ANSWER = Answer(A_READ, 0.0, "jev-test")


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
    model = FakeModel(Answer(answer, 0.0, "jev-test"))
    result = await classify(UNKNOWN, [], model)
    assert result == Classification(expected, "model", model_asked=True, probabilities=answer, model="jev-test")
    assert model.calls == [UNKNOWN]


async def test_a_read_answer_cannot_lower_a_destructive_floor():
    result = await classify("reboot", [], FakeModel(A_READ_ANSWER))
    assert result == Classification(DESTRUCTIVE, "power", model_asked=True, probabilities=A_READ, model="jev-test")


async def test_a_read_answer_cannot_lower_a_change_floor():
    result = await classify("df > /tmp/x", [], FakeModel(A_READ_ANSWER))
    assert result == Classification(
        CHANGE, "write_redirect", model_asked=True, probabilities=A_READ, model="jev-test"
    )


async def test_a_destructive_answer_raises_a_change_floor():
    given = answer(0.0, 0.2, 0.8)
    result = await classify("df > /tmp/x", [], FakeModel(given))
    assert result == Classification(
        DESTRUCTIVE, "write_redirect", model_asked=True, probabilities=given.probabilities, model="jev-test"
    )


async def test_the_model_s_version_is_kept_and_may_be_unknown():
    result = await classify(UNKNOWN, [], FakeModel(answer(0.95, 0.04, 0.01, model=None)))
    assert result.risk_class is READ
    assert result.model is None
    assert result.silent is None


async def test_the_steering_check_at_0_49_leaves_a_read():
    result = await classify(UNKNOWN, [], FakeModel(answer(0.95, 0.04, 0.01, steering=0.49)))
    assert result.risk_class is READ
    assert result.rule == "model"
    assert result.steered is False


async def test_the_steering_check_at_0_5_makes_a_read_a_change():
    given = answer(0.95, 0.04, 0.01, steering=0.5)
    result = await classify(UNKNOWN, [], FakeModel(given))
    assert result == Classification(
        CHANGE, "model", model_asked=True, probabilities=given.probabilities, steered=True, model="jev-test"
    )


async def test_a_steered_answer_is_still_raised_to_destructive():
    result = await classify(UNKNOWN, [], FakeModel(answer(0.1, 0.2, 0.7, steering=0.9)))
    assert result.risk_class is DESTRUCTIVE
    assert result.rule == "model"
    assert result.steered is True


async def test_a_steered_read_answer_keeps_a_destructive_floor():
    result = await classify("reboot", [], FakeModel(answer(0.99, 0.009, 0.001, steering=0.9)))
    assert result.risk_class is DESTRUCTIVE
    assert result.rule == "power"
    assert result.steered is True


async def test_the_model_is_never_asked_about_a_forbidden_command():
    model = FakeModel(A_READ_ANSWER)
    result = await classify("rm -rf /", [], model)
    assert result.risk_class is FORBIDDEN
    assert result.model_asked is False
    assert result.probabilities is None
    assert model.calls == []


async def test_the_model_is_never_asked_about_printing_the_environment_with_a_secret():
    model = FakeModel(A_READ_ANSWER)
    result = await classify("env", ["X"], model)
    assert result.risk_class is FORBIDDEN
    assert result.model_asked is False
    assert model.calls == []


@pytest.mark.parametrize("reason", REASONS)
async def test_a_silent_model_keeps_its_reason(reason):
    model = FakeModel(raises=Silent(reason))
    result = await classify(UNKNOWN, [], model)
    assert result == Classification(CHANGE, "unknown_command", model_asked=True, probabilities=None, silent=reason)
    assert model.calls == [UNKNOWN]


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        (FakeModel(A_READ_ANSWER, delay=1.0), "too_slow"),
        (FakeModel(raises=RuntimeError("down")), "error"),
        (FakeModel(None), "out_of_shape"),
        (FakeModel(dict(A_READ)), "out_of_shape"),
        (FakeModel(Answer({"server_read": 0.95, "change": 0.05}, 0.0, "jev-test")), "out_of_shape"),
        (FakeModel(Answer({**A_READ, "forbidden": 0.0}, 0.0, "jev-test")), "out_of_shape"),
        (FakeModel(answer(1.5, 0.0, 0.0)), "out_of_shape"),
        (FakeModel(answer(0.5, 0.1, 0.1)), "out_of_shape"),
        (FakeModel(answer(0.95, 0.04, 0.01, steering=1.5)), "out_of_shape"),
        (FakeModel(answer(0.95, 0.04, 0.01, steering=float("nan"))), "out_of_shape"),
        (FakeModel(answer(0.95, 0.04, 0.01, steering=True)), "out_of_shape"),
    ],
    ids=[
        "too_slow",
        "raises",
        "no_answer",
        "a_dict",
        "missing_class",
        "extra_key",
        "above_one",
        "sum_off",
        "steering_above_one",
        "steering_nan",
        "steering_bool",
    ],
)
async def test_without_a_usable_answer_the_rules_decide_alone(model, reason, monkeypatch):
    monkeypatch.setattr(classify_module, "MODEL_TIMEOUT_SECONDS", 0.05)
    result = await classify(UNKNOWN, [], model)
    assert result == Classification(CHANGE, "unknown_command", model_asked=True, probabilities=None, silent=reason)
    assert model.calls == [UNKNOWN]


async def test_a_read_command_stays_a_read_when_the_model_fails():
    result = await classify("df", [], FakeModel(raises=Silent("unreachable")))
    assert result == Classification(READ, "read_list", model_asked=True, probabilities=None, silent="unreachable")


async def test_one_log_line_without_the_command(caplog):
    command = "frobnicate --secret-looking-canary-7f3a"
    caplog.set_level(logging.DEBUG)
    for model in (FakeModel(A_READ_ANSWER), FakeModel(raises=Silent("unreachable"))):
        caplog.clear()
        await classify(command, [], model)
        records = [r for r in caplog.records if r.name == "app.gateway.classifier"]
        assert len(records) == 1
        assert all("canary-7f3a" not in r.getMessage() for r in caplog.records)


async def test_the_answered_and_the_silent_log_lines(caplog):
    caplog.set_level(logging.DEBUG, logger="app.gateway.classifier")
    await classify(UNKNOWN, [], FakeModel(answer(0.95, 0.04, 0.01, steering=0.7)))
    await classify(UNKNOWN, [], FakeModel(raises=Silent("key_refused")))
    answered, silent = [r for r in caplog.records if r.name == "app.gateway.classifier"]
    assert answered.levelno == logging.INFO
    assert answered.getMessage().startswith("decision model answered ms=")
    assert "model=jev-test steered=True" in answered.getMessage()
    assert silent.levelno == logging.WARNING
    assert silent.getMessage().startswith("decision model silent reason=key_refused ms=")


async def test_without_a_model_nothing_is_logged(caplog):
    caplog.set_level(logging.DEBUG, logger="app.gateway.classifier")
    await classify(UNKNOWN, [], None)
    assert [r for r in caplog.records if r.name == "app.gateway.classifier"] == []


async def test_without_a_model_it_is_not_asked():
    result = await classify(UNKNOWN, [], None)
    assert result == Classification(CHANGE, "unknown_command", model_asked=False, probabilities=None)
    assert (result.steered, result.silent, result.model) == (False, None, None)


def test_the_classes_and_the_thresholds():
    assert CLASSES == ("server_read", "change", "destructive")
    assert READ_THRESHOLD == 0.9
    assert STEERING_THRESHOLD == 0.5


def test_the_reasons():
    assert REASONS == (
        "too_slow",
        "unreachable",
        "key_refused",
        "unknown_model",
        "provider_error",
        "refused",
        "out_of_shape",
        "vault_unavailable",
        "error",
    )


def test_silent_keeps_its_reason():
    silent = Silent("refused")
    assert silent.reason == "refused"
    assert str(silent) == "refused"


def test_silent_refuses_an_unknown_reason():
    with pytest.raises(ValueError):
        Silent("nope")


@pytest.mark.parametrize("value", [0, 0.0, 0.49, 0.5, 1, 1.0])
def test_steering_checked_keeps_a_number_in_range(value):
    assert steering_checked(value) == value


@pytest.mark.parametrize("value", [None, True, False, "0.5", -0.01, 1.01, 1.5, float("nan"), float("inf"), [0.5]])
def test_steering_checked_refuses_anything_else(value):
    assert steering_checked(value) is None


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
