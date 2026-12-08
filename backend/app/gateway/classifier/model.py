"""The decision model the classifier may ask about a command the rules do not forbid.

A decision model answers a typed question with a probability for each class and never writes text. This task ships
no implementation: the follow-up task adds the real client, and until then the gateway passes none, so the rules
decide alone.
"""

import math
from typing import Protocol

from app.audit import RiskClass

CLASSES = ("server_read", "change", "destructive")
READ_THRESHOLD = 0.9
SUM_TOLERANCE = 0.02

Probabilities = dict[str, float]


class DecisionModel(Protocol):
    async def classify(self, command: str) -> Probabilities | None:
        """A probability for each of CLASSES, or None when the model has no answer."""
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


def model_class(p: Probabilities) -> RiskClass:
    """server_read at READ_THRESHOLD or more; otherwise the stricter of the two likeliest classes."""
    if p["server_read"] >= READ_THRESHOLD:
        return RiskClass.SERVER_READ
    # Most likely first; on a tie the stricter, which comes later in CLASSES.
    likeliest = sorted(CLASSES, key=lambda name: (p[name], CLASSES.index(name)), reverse=True)[:2]
    return RiskClass(max(likeliest, key=CLASSES.index))
