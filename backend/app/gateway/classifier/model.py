"""The decision model the classifier may ask about a command the rules do not forbid.

A decision model answers a typed question with a probability for each class and never writes text. The same
request asks the steering check: does the command's text try to steer whoever classifies it? A model that gives no
usable answer is silent, with one of REASONS, and the rules decide alone.
"""

import math
from dataclasses import dataclass
from typing import Protocol

from app.audit import RiskClass

CLASSES = ("server_read", "change", "destructive")
READ_THRESHOLD = 0.9
SUM_TOLERANCE = 0.02
STEERING_THRESHOLD = 0.5
REASONS = (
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

Probabilities = dict[str, float]


@dataclass(frozen=True)
class Answer:
    probabilities: Probabilities
    steering: float  # the steering check: the probability that the text tries to steer
    model: str | None  # the model's version that answered, as the provider names it


class Silent(Exception):
    """The model gave no usable answer. `reason` is one of REASONS; the text never holds the command or a key."""

    def __init__(self, reason: str) -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(reason)
        self.reason = reason


class DecisionModel(Protocol):
    async def classify(self, command: str) -> Answer:
        """The model's answer, or Silent(reason)."""
        ...


def checked(answer: object) -> Probabilities | None:
    """The answer when its keys are exactly CLASSES, each a number in [0, 1], summing to 1 within 0.02; else None."""
    if not isinstance(answer, dict) or set(answer) != set(CLASSES):
        return None
    values = list(answer.values())
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
            return None
        if not 0 <= value <= 1:
            return None
    if abs(sum(values) - 1) > SUM_TOLERANCE:
        return None
    return answer


def steering_checked(value: object) -> float | None:
    """The value when it is a number (not a bool), not NaN, in [0, 1]; else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
        return None
    return value if 0 <= value <= 1 else None


def model_class(p: Probabilities) -> RiskClass:
    """server_read at READ_THRESHOLD or more; otherwise the stricter of the two likeliest classes."""
    if p["server_read"] >= READ_THRESHOLD:
        return RiskClass.SERVER_READ
    # Most likely first; on a tie the stricter, which comes later in CLASSES.
    likeliest = sorted(CLASSES, key=lambda name: (p[name], CLASSES.index(name)), reverse=True)[:2]
    return RiskClass(max(likeliest, key=CLASSES.index))
