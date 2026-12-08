"""Gives a command its risk class.

The rules decide alone whether a command is forbidden. For every other command they set a floor, the lowest class
the command may get. Without a decision model the floor is the class; a command without a floor is a server read
when every part is on the read list, and a change otherwise.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from app.audit import RiskClass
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

RANK = {RiskClass.SERVER_READ: 0, RiskClass.CHANGE: 1, RiskClass.DESTRUCTIVE: 2, RiskClass.FORBIDDEN: 3}


def stricter(a: RiskClass, b: RiskClass) -> RiskClass:
    """The stricter of two classes; `a` when they are the same."""
    return a if RANK[a] >= RANK[b] else b


@dataclass(frozen=True)
class Classification:
    risk_class: RiskClass
    rule: str  # the rule that blocked or set the floor; "read_list" or "unknown_command" for rules alone
    model_asked: bool
    probabilities: dict[str, float] | None


async def classify(command: str, secret_names: Sequence[str], model: None) -> Classification:
    """The class of `command`. `secret_names` are the secrets the call names: with any, printing the environment
    is forbidden too."""
    parsed = parse(command, known_program)
    blocked = _forbidden(command, parsed, bool(secret_names))
    if blocked:
        return Classification(RiskClass.FORBIDDEN, blocked, model_asked=False, probabilities=None)

    floor = _floor(parsed)
    if floor:
        risk_class, rule = floor
    elif parsed.parts and all(is_read(part) for part in parsed.parts):
        risk_class, rule = RiskClass.SERVER_READ, "read_list"
    else:
        risk_class, rule = RiskClass.CHANGE, "unknown_command"
    return Classification(risk_class, rule, model_asked=False, probabilities=None)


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
