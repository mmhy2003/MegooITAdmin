"""The request and response bodies of /api/server-groups/{group_id}/protected-processes and of the actions under
/api/servers/{server_id}/processes/{pid}."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.remote.policy import clean_reason
from app.remote.terminal import MAX_REASON

MAX_NAME = 15  # the kernel's limit of a process name (comm)


class NameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        """Stripped, 1 to MAX_NAME characters, without whitespace, control characters or "/"; else 422."""
        value = value.strip()
        if not 1 <= len(value) <= MAX_NAME:
            raise ValueError(f"1 to {MAX_NAME} characters")
        if any(char.isspace() or not char.isprintable() or char == "/" for char in value):
            raise ValueError("no whitespace, control characters or /")
        return value


class NameOut(BaseModel):
    id: UUID
    name: str
    created_at: datetime


class ProtectedOut(BaseModel):
    # Whether the person adds and removes names: the Owner, or an Admin of the group.
    can_manage: bool
    # By name.
    names: list[NameOut]


class _ActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The process's start time in clock ticks since boot: with the path's PID, the process the person confirmed.
    start: Annotated[int, Field(ge=0)]
    reason: str | None = None

    @field_validator("reason")
    @classmethod
    def _reason(cls, reason: str | None) -> str | None:
        """Trimmed, None when nothing is left, at most MAX_REASON characters; else 422."""
        reason = clean_reason(reason)
        if reason is not None and len(reason) > MAX_REASON:
            raise ValueError(f"a reason is at most {MAX_REASON} characters")
        return reason


class SignalIn(_ActionIn):
    signal: Literal["TERM", "KILL", "HUP", "STOP", "CONT"]


class PriorityIn(_ActionIn):
    # The nice value: -20 (first) to 19 (last).
    priority: Annotated[int, Field(ge=-20, le=19)]


class ActionOut(BaseModel):
    # The process's name, as the server read it just before the action.
    name: str
    pid: int
    at: datetime
