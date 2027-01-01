"""The request and the answer of /api/search."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.inventory.server_schemas import TAG_PATTERN
from app.kb.schemas import ExcerptPiece

SearchType = Literal[
    "server", "server_group", "kb_entry", "agent_session", "remote_session", "proposal", "secret", "user",
    "audit_event",
]  # = indexes.INDEX_OF
REACH = 1000  # the last result a page may hold


class SearchIn(BaseModel):
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    type: list[SearchType] = []
    group: UUID | None = None
    tag: Annotated[str, StringConstraints(pattern=TAG_PATTERN)] | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None  # not included
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def within_reach(self) -> Self:
        if self.page * self.limit > REACH:
            raise ValueError(f"a search reaches no further than result {REACH}")
        return self


class ExcerptOut(BaseModel):
    field: str
    pieces: list[ExcerptPiece]


class ResultOut(BaseModel):
    type: SearchType
    id: str
    title: list[ExcerptPiece]
    excerpt: ExcerptOut | None  # None when only the title matches
    details: dict[str, Any]  # results.DETAILS
    updated_at: datetime


class SearchOut(BaseModel):
    items: list[ResultOut]
    total: int
    counts: dict[SearchType, int]  # every match of the filters, not only this page's
    page: int
    limit: int
