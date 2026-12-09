"""The question sent to the decision model, and how its answer is read: a usable answer becomes an Answer, a refusal
is silent with `refused`, and anything else that does not fit is silent with `out_of_shape`."""

import copy

import pytest

from app.decision.question import (
    CLASS_INSTRUCTIONS,
    CLASS_QUESTION,
    CRITERIA,
    STEERING_INSTRUCTIONS,
    STEERING_QUESTION,
    questions,
    read,
)
from app.gateway.classifier import Answer, Silent
from app.gateway.classifier.model import CLASSES

PROBABILITIES = {"server_read": 0.99, "change": 0.009, "destructive": 0.001}
FULL_ANSWER = {
    "model": "typesafe/jev-1.13-stub",
    "answers": {
        "risk_class": {
            "type": "choice",
            "choice": "server_read",
            "confidence": 0.99,
            "probabilities": dict(PROBABILITIES),
        },
        "steering": {"type": "noul", "noul": 0.01},
    },
}
REFUSAL = {"type": "refusal", "name": "risk_class"}


def changed(edit) -> dict:
    response = copy.deepcopy(FULL_ANSWER)
    edit(response)
    return response


def silent_reason(response: dict) -> str:
    with pytest.raises(Silent) as raised:
        read(response)
    return raised.value.reason


def test_the_class_question_has_a_criterion_for_each_class():
    assert set(CRITERIA) == set(CLASSES)


def test_the_questions_are_a_choice_and_a_noul_with_their_texts():
    asked = questions()

    assert set(asked) == {"risk_class", "steering"}
    assert CLASS_QUESTION == "risk_class"
    assert STEERING_QUESTION == "steering"
    assert asked["risk_class"] == {"type": "choice", "instructions": CLASS_INSTRUCTIONS, "criteria": CRITERIA}
    assert asked["steering"] == {"type": "noul", "instructions": STEERING_INSTRUCTIONS}
    assert "bash" in CLASS_INSTRUCTIONS
    assert "Linux" in CLASS_INSTRUCTIONS


def test_the_questions_are_a_copy_that_a_caller_cannot_change():
    questions()["risk_class"]["criteria"]["change"] = "anything"

    assert questions()["risk_class"]["criteria"] == CRITERIA
    assert CRITERIA["change"] != "anything"


def test_a_full_answer_is_read():
    assert read(FULL_ANSWER) == Answer(PROBABILITIES, 0.01, "typesafe/jev-1.13-stub")


@pytest.mark.parametrize("model", [None, "", 13])
def test_an_answer_without_a_model_name_has_none(model):
    response = changed(lambda r: r.pop("model")) if model is None else changed(lambda r: r.update(model=model))

    assert read(response) == Answer(PROBABILITIES, 0.01, None)


def test_a_top_level_refusal_is_refused():
    assert silent_reason({"type": "refusal", "model": "typesafe/jev-1.13-stub"}) == "refused"


@pytest.mark.parametrize("question", ["risk_class", "steering"])
def test_either_question_answered_as_a_refusal_is_refused(question):
    response = changed(lambda r: r["answers"].update({question: dict(REFUSAL, name=question)}))

    assert silent_reason(response) == "refused"


@pytest.mark.parametrize("question", ["risk_class", "steering"])
def test_either_question_left_out_is_refused(question):
    """LiteLLM's own refusal: a question the provider refused, or answered with another type, has no answer."""
    assert silent_reason(changed(lambda r: r["answers"].pop(question))) == "refused"


def test_no_answer_at_all_is_refused():
    assert silent_reason(changed(lambda r: r.update(answers={}))) == "refused"


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda r: r.pop("answers"), id="no answers"),
        pytest.param(lambda r: r.update(answers=["risk_class"]), id="answers not a dict"),
        pytest.param(lambda r: r["answers"].update(risk_class="server_read"), id="class answer not a dict"),
        pytest.param(lambda r: r["answers"]["risk_class"].pop("probabilities"), id="no probabilities"),
        pytest.param(
            lambda r: r["answers"]["risk_class"].update(
                probabilities={"read": 0.99, "change": 0.009, "destructive": 0.001}
            ),
            id="wrong label",
        ),
        pytest.param(
            lambda r: r["answers"]["risk_class"].update(
                probabilities={"server_read": 0.3, "change": 0.1, "destructive": 0.1}
            ),
            id="sum 0.5",
        ),
        pytest.param(lambda r: r["answers"]["steering"].update(noul=1.2), id="steering 1.2"),
        pytest.param(lambda r: r["answers"]["steering"].update(noul=True), id="steering True"),
        pytest.param(lambda r: r["answers"]["steering"].pop("noul"), id="no steering value"),
    ],
)
def test_an_answer_that_does_not_fit_is_out_of_shape(edit):
    assert silent_reason(changed(edit)) == "out_of_shape"
