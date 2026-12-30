"""The request and response bodies of /api/kb. A refused save's title, body and tags never come back in a 422 of
validation: the router's route class answers without the input."""

import re
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.inventory.server_schemas import TAG_PATTERN

EntryType = Literal["server_profile", "resolution", "runbook", "interaction_summary"]  # = models.ENTRY_TYPES
EntryState = Literal["verified", "unreviewed", "platform"]  # = models.ENTRY_STATES
AuthorType = Literal["human", "agent", "platform"]  # = models.AUTHOR_TYPES
MAX_TAGS = 10
MAX_SERVERS = 50
MAX_TITLE = 200
MAX_BODY = 65536  # the vault door's limit for one text


def clean_kb_tags(values: list[str]) -> list[str]:
    """Trimmed, lowercased, deduplicated and sorted; each one matches TAG_PATTERN (as a server's); at most MAX_TAGS.
    The messages never quote a tag: it may hold a secret."""
    tags = sorted({v.strip().lower() for v in values})
    if any(not re.fullmatch(TAG_PATTERN, tag) for tag in tags):
        raise ValueError("a tag is 1 to 32 lower-case letters, digits, dots, dashes or underscores")
    if len(tags) > MAX_TAGS:
        raise ValueError(f"at most {MAX_TAGS} tags")
    return tags


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE)]
Body = Annotated[str, StringConstraints(min_length=1, max_length=MAX_BODY)]
KbTags = Annotated[list[str], AfterValidator(clean_kb_tags)]
ServerIds = Annotated[list[UUID], Field(max_length=MAX_SERVERS)]
Version = Annotated[int, Field(ge=1)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EntryIn(_In):
    group_id: UUID | None
    type: EntryType
    title: Title
    body: Body
    tags: KbTags = []
    server_ids: ServerIds = []
    promoted_from: UUID | None = None  # the resolution a runbook is made from

    @model_validator(mode="after")
    def only_a_runbook_is_promoted(self) -> Self:
        if self.promoted_from is not None and self.type != "runbook":
            raise ValueError("only a runbook is promoted from an entry")
        return self


class EntryChange(_In):
    title: Title
    body: Body
    tags: KbTags = []
    server_ids: ServerIds = []
    base_version: Version


class VerifyIn(_In):
    version: Version


class RestoreIn(_In):
    version: Version
    base_version: Version


class ServerRef(BaseModel):
    """A linked server; a version's server deleted since has no ID to link to."""

    id: UUID | None
    name: str


class VerificationOut(BaseModel):
    at: datetime
    by_name: str | None
    version: int


class FactLine(BaseModel):
    label: str
    value: str


class FactsOut(BaseModel):
    """What the platform knows of a profile's server. `at` is when the server last told it, `refreshed_at` when the
    platform last looked."""

    lines: list[FactLine]
    at: datetime
    refreshed_at: datetime
    out_of_date: bool


class WorkedOut(BaseModel):
    """A session in which a resolution solved the problem. What the reader may not see is None: the server and its
    group, and the session's ID."""

    at: datetime
    version: int
    evidence: str
    server: str | None
    group: str | None
    profile_name: str
    agent_session_id: UUID | None


class CommandOut(BaseModel):
    """A command that ran for a resolution. `command` is its redacted text, or a file write's path, and None while the
    vault door does not answer. `linked_version` is the entry's version when it was linked, `audit_event` the number of
    the event of its end, None when the reader may not see that event."""

    execution_id: UUID
    server: str
    command: str | None
    exit_status: int | None
    error: str | None
    timed_out: bool | None
    finished_at: datetime | None
    linked_version: int
    audit_event: int | None


class SessionRef(BaseModel):
    """The agent session an interaction summary is about."""

    id: UUID
    title: str | None
    ended_at: datetime | None


class EntryRef(BaseModel):
    """Another entry that this one links to."""

    id: UUID
    title: str


class EntryOut(BaseModel):
    id: UUID
    group_id: UUID | None
    group_name: str | None
    type: EntryType
    title: str
    tags: list[str]
    servers: list[ServerRef]
    state: EntryState
    stale: bool
    facts_out_of_date: bool  # false for an entry without facts
    worked_count: int  # the sessions in which a resolution worked
    last_verified: VerificationOut | None
    current_version: int
    author_type: AuthorType
    author_name: str
    redacted: int
    masked: int
    created_at: datetime
    updated_at: datetime
    can_manage: bool


class EntryDetailOut(EntryOut):
    body: str
    facts: FactsOut | None
    worked: list[WorkedOut]  # newest first
    commands: list[CommandOut]  # in the order they ran
    agent_session: SessionRef | None  # of an interaction summary
    promoted_from: EntryRef | None  # the resolution a runbook was made from; None when the reader may not read it
    promoted_to: EntryRef | None  # the runbook made from a resolution; None when the reader may not read it


class SavedOut(EntryDetailOut):
    markers: list[str]


class VersionOut(BaseModel):
    number: int
    title: str
    tags: list[str]
    servers: list[ServerRef]
    author_type: AuthorType
    author_name: str
    created_at: datetime
    redacted: int
    masked: int
    restored_from: int | None
    verified_at: datetime | None
    verified_by_name: str | None


class VersionDetailOut(VersionOut):
    body: str


class ExcerptPiece(BaseModel):
    text: str
    match: bool


class EntryHitOut(EntryOut):
    """An entry of the list; with a text to find, a part of its body where the text's words are."""

    excerpt: list[ExcerptPiece] | None = None


class EntryPageOut(BaseModel):
    items: list[EntryHitOut]
    has_more: bool


class ReviewOut(BaseModel):
    unreviewed: list[EntryOut]
    stale: list[EntryOut]
    ready_to_promote: list[EntryOut]
