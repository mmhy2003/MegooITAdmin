"""The request and response bodies of /api/decision-model."""

from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, StringConstraints

MAX_API_BASE = 2048


def _blank_is_none(value: object) -> object:
    """A blank text is no value: the page sends "" for an empty field."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _web_address(value: str | None) -> str | None:
    """An http or https address with a host."""
    if value is None:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("the API base is an http or https address with a host")
    return value


ApiBase = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_API_BASE)] | None,
    BeforeValidator(_blank_is_none),
    AfterValidator(_web_address),
]


class DecisionModelIn(BaseModel):
    """The whole settings. api_key omitted or None keeps the saved key, "" removes it, and any other text replaces
    it."""

    enabled: bool
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    api_base: ApiBase = None
    api_key: Annotated[str | None, Field(max_length=4096)] = None


class DecisionModelOut(BaseModel):
    enabled: bool
    model: str | None
    api_base: str | None
    key_set: bool
    key_changed_at: datetime | None
    updated_at: datetime


class DecisionTestOut(BaseModel):
    """The model's answer about the sample command, or the reason it was silent. ms is how long the Test took."""

    ok: bool
    ms: int
    model: str | None
    probabilities: dict[str, float] | None
    steering: float | None
    reason: str | None
