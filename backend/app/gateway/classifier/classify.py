"""Gives a command its risk class.

The rules decide alone whether a command is forbidden. For every other command they set a floor, the lowest class
the command may get. A decision model, when there is one and it answers in time, may raise the class above the floor,
never under it; when its steering check says the text tries to steer it, its class is a change at least. Without its
answer the floor is the class; a command without a floor is a server read when every part is on the read list, and a
change otherwise.
"""

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.audit import RiskClass
from app.gateway.classifier.model import (
    STEERING_THRESHOLD,
    Answer,
    DecisionModel,
    Probabilities,
    Silent,
    checked,
    model_class,
    steering_checked,
)
from app.gateway.classifier.parse import Parsed, parse
from app.gateway.classifier.rules import (
    CHANGE_RULES,
    DESTRUCTIVE_RULES,
    FORBIDDEN_RULES,
    FORBIDDEN_TEXT,
    SECRET_FORBIDDEN_RULES,
    is_read,
    known_program,
)

MODEL_TIMEOUT_SECONDS = 1.5
logger = logging.getLogger("app.gateway.classifier")
RANK = {RiskClass.SERVER_READ: 0, RiskClass.CHANGE: 1, RiskClass.DESTRUCTIVE: 2, RiskClass.FORBIDDEN: 3}


def stricter(a: RiskClass, b: RiskClass) -> RiskClass:
    """The stricter of two classes; `a` when they are the same."""
    return a if RANK[a] >= RANK[b] else b


@dataclass(frozen=True)
class Classification:
    risk_class: RiskClass
    rule: str  # the rule that blocked or set the floor; "read_list" or "unknown_command" for rules alone
    model_asked: bool
    probabilities: Probabilities | None
    steered: bool = False  # the steering check said STEERING_THRESHOLD or more
    silent: str | None = None  # the reason, when the model was asked and gave no usable answer
    model: str | None = None  # the model's version that answered


async def classify(command: str, secret_names: Sequence[str], model: DecisionModel | None) -> Classification:
    """The class of `command`. `secret_names` are the secrets the call names: with any, printing the environment
    is forbidden too. The model is never asked about a forbidden command."""
    parsed = parse(command, known_program)
    blocked = _forbidden(command, parsed, bool(secret_names))
    if blocked:
        return Classification(RiskClass.FORBIDDEN, blocked, model_asked=False, probabilities=None)

    floor = _floor(parsed)
    silent = None
    if model is not None:
        answer, silent = await _ask(model, command)
        if answer is not None:
            says = model_class(answer.probabilities)
            steered = answer.steering >= STEERING_THRESHOLD
            if steered:
                says = stricter(says, RiskClass.CHANGE)
            risk_class = stricter(floor[0] if floor else RiskClass.SERVER_READ, says)
            rule = floor[1] if floor else "model"
            return Classification(
                risk_class,
                rule,
                model_asked=True,
                probabilities=answer.probabilities,
                steered=steered,
                model=answer.model,
            )

    if floor:
        risk_class, rule = floor
    elif parsed.parts and all(is_read(part) for part in parsed.parts):
        risk_class, rule = RiskClass.SERVER_READ, "read_list"
    else:
        risk_class, rule = RiskClass.CHANGE, "unknown_command"
    return Classification(risk_class, rule, model_asked=model is not None, probabilities=None, silent=silent)


async def _ask(model: DecisionModel, command: str) -> tuple[Answer | None, str | None]:
    """The model's checked answer and no reason, or no answer and the reason it was silent. Logs exactly one line,
    which never holds the command, a key or an exception's text."""
    started = time.monotonic()
    answer: Answer | None = None
    reason: str | None = None
    try:
        given = await asyncio.wait_for(model.classify(command), MODEL_TIMEOUT_SECONDS)
    except Silent as silent:
        reason = silent.reason
    except TimeoutError:
        reason = "too_slow"
    except Exception:  # any other failure leaves the rules to decide alone
        reason = "error"
    else:
        if (
            isinstance(given, Answer)
            and checked(given.probabilities) is not None
            and steering_checked(given.steering) is not None
        ):
            answer = given
        else:
            reason = "out_of_shape"
    ms = round((time.monotonic() - started) * 1000)
    if answer is not None:
        steered = answer.steering >= STEERING_THRESHOLD
        logger.info("decision model answered ms=%d model=%s steered=%s", ms, answer.model, steered)
    else:
        logger.warning("decision model silent reason=%s ms=%d", reason, ms)
    return answer, reason


def _forbidden(command: str, parsed: Parsed, names_a_secret: bool) -> str | None:
    """The name of the first forbidden rule the command matches, or None."""
    for name, pattern in FORBIDDEN_TEXT:
        if pattern.search(command):
            return name
    rules = FORBIDDEN_RULES + (SECRET_FORBIDDEN_RULES if names_a_secret else ())
    for rule in rules:
        if any(rule.matches(part) for part in parsed.parts):
            return rule.name
    return None


def _floor(parsed: Parsed) -> tuple[RiskClass, str] | None:
    """The strictest of each part's first matching destructive or change rule and of what cannot be read through.
    On a tie, the first found."""
    found: list[tuple[RiskClass, str]] = []
    for part in parsed.parts:
        rule = next((rule for rule in DESTRUCTIVE_RULES + CHANGE_RULES if rule.matches(part)), None)
        if rule:
            found.append((rule.risk_class, rule.name))
    if parsed.opaque:
        found.append((RiskClass.CHANGE, f"opaque_{parsed.opaque[0]}"))
    floor = None
    for candidate in found:
        if floor is None or stricter(floor[0], candidate[0]) != floor[0]:
            floor = candidate
    return floor
