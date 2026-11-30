"""The request and response bodies of the remote access routes."""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.remote.policy import SessionHours, clean_reason

MAX_TERMINATE_REASON = 500


class SecondFactorIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)  # a current TOTP code


class SecondFactorOut(BaseModel):
    # Until when this browser may open the group's terminals without another code.
    fresh_until: datetime


class TerminalAccessOut(BaseModel):
    """What a person needs to open a terminal on a server: the accounts it may sign in as and the group's policy."""

    accounts: list[str]
    require_reason: bool
    require_second_factor: bool
    # Until when this browser's last code for the group holds, or None.
    second_factor_fresh_until: datetime | None
    hours: SessionHours | None
    hours_allow_now: bool
    # The clock in the hours' time zone, HH:MM; None without hours.
    local_time: str | None
    idle_minutes: int


# live: the session is open; deleted: retention removed it; not_recorded: it never had one.
RecordingState = Literal["live", "available", "deleted", "not_recorded"]


class RemoteSessionOut(BaseModel):
    """A terminal session, as the Audit page lists it. The server's name and group are those at open."""

    id: UUID
    user_id: UUID
    user_name: str
    # None once the server is removed.
    server_id: UUID | None
    server_name: str
    server_group_id: UUID
    # None once the group is removed.
    group_name: str | None
    account: str
    reason: str | None
    source_ip: str | None
    started_at: datetime
    ended_at: datetime | None
    end_reason: str | None
    exit_status: int | None
    # The Owner who ended the session, and what they wrote.
    ended_by_name: str | None
    end_note: str | None
    recording_state: RecordingState
    recording_bytes: int | None
    # The last day the recording is kept, when it is available.
    recording_until: date | None


class RemoteSessionPerson(BaseModel):
    id: UUID
    name: str


class RemoteSessionList(BaseModel):
    items: list[RemoteSessionOut]
    has_more: bool
    # Everyone with a session, by name, and every server name a session was on, sorted: the filters' choices.
    people: list[RemoteSessionPerson]
    servers: list[str]


class TerminateIn(BaseModel):
    """An Owner's reason for ending a live session: trimmed, at most 500 characters, or none."""

    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, StringConstraints(max_length=2000)] | None = None

    @field_validator("reason")
    @classmethod
    def _cleaned(cls, reason: str | None) -> str | None:
        reason = clean_reason(reason)
        if reason is not None and len(reason) > MAX_TERMINATE_REASON:
            raise ValueError(f"a reason is at most {MAX_TERMINATE_REASON} characters")
        return reason


class TerminateOut(BaseModel):
    # Whether the session's row closed within TERMINATE_WAIT seconds.
    closed: bool
