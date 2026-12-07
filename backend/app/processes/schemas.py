"""The request and response bodies of /api/server-groups/{group_id}/protected-processes, of the actions under
/api/servers/{server_id}/processes/{pid} and on a server's units and containers, and of a server's unit and container
listings and a unit's log lines."""

from datetime import datetime
from typing import Annotated, Literal, get_args
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.processes.listing import LiveContainer, LogLine, Unit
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


class _Reasoned(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = None

    @field_validator("reason")
    @classmethod
    def _reason(cls, reason: str | None) -> str | None:
        """Trimmed, None when nothing is left, at most MAX_REASON characters; else 422."""
        reason = clean_reason(reason)
        if reason is not None and len(reason) > MAX_REASON:
            raise ValueError(f"a reason is at most {MAX_REASON} characters")
        return reason


class _ActionIn(_Reasoned):
    # The process's start time in clock ticks since boot: with the path's PID, the process the person confirmed.
    start: Annotated[int, Field(ge=0)]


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


class UnitActionIn(_Reasoned):
    verb: Literal["start", "stop", "restart", "reload", "enable", "disable"]


class ContainerActionIn(_Reasoned):
    verb: Literal["start", "stop", "restart"]


class WorkloadActionOut(BaseModel):
    # The unit, or the container's name (else its id's first 12 characters).
    name: str
    verb: str
    at: datetime


ListingStatus = Literal["ok", "not_available", "denied", "timeout", "failed", "worker_unavailable",
                        "host_key_not_pinned", "host_key_changed", "unreachable", "key_refused", "ssh_error",
                        "vault_unavailable"]
LISTING_STATUSES: tuple[str, ...] = get_args(ListingStatus)


class UnitsOut(BaseModel):
    status: ListingStatus
    read_at: datetime | None
    truncated: bool
    # The group's "Require a reason": Stop and Disable then need one.
    require_reason: bool
    units: list[Unit]


class LiveContainersOut(BaseModel):
    status: ListingStatus
    read_at: datetime | None
    # The server's seconds since boot, which two listings' CPU times are compared on.
    clock: float | None
    # The group's "Require a reason": Stop then needs one.
    require_reason: bool
    containers: list[LiveContainer]


class UnitLinesOut(BaseModel):
    status: ListingStatus
    read_at: datetime | None
    lines: list[LogLine]
