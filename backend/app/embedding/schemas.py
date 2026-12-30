"""The request and response bodies of /api/embedding-model."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from app.decision.schemas import ApiBase


class EmbeddingModelIn(BaseModel):
    """The whole settings. api_key omitted or None keeps the saved key, "" removes it, and any other text replaces
    it."""

    enabled: bool
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    api_base: ApiBase = None
    api_key: Annotated[str | None, Field(max_length=4096)] = None


class EmbeddingModelOut(BaseModel):
    """The settings, how many entries are ready of how many, and why the gateway's loop last stopped and when it tries
    again."""

    enabled: bool
    model: str | None
    api_base: str | None
    key_set: bool
    key_changed_at: datetime | None
    updated_at: datetime
    ready: int
    total: int
    last_failure: str | None
    last_failure_at: datetime | None
    retry_at: datetime | None


class EmbeddingTestOut(BaseModel):
    """How many numbers the model gave for the sample text, or the reason it gave none. ms is how long the Test
    took."""

    ok: bool
    ms: int
    dimensions: int | None
    reason: str | None
