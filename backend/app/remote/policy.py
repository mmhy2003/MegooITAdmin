"""The rules of a group's remote access policy: its shape, the hours new sessions may open in, and the first refusal
of an attempt. Pure: no database, no clock of its own."""

from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.inventory.models import Server, ServerGroup

Clock = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
HoursProblem = Literal["no_days", "same_times", "unknown_time_zone"]


class SessionHours(BaseModel):
    """The days (ISO, 1 = Monday) and the local times, from inclusive to exclusive, new sessions may open in. A window
    whose end comes before its start runs overnight and belongs to the day it starts."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    days: list[Annotated[int, Field(ge=1, le=7)]] = Field(max_length=7)
    from_: Clock = Field(alias="from")
    to: Clock
    time_zone: Annotated[str, StringConstraints(min_length=1, max_length=64)]

    @field_validator("days")
    @classmethod
    def _sorted_once(cls, values: list[int]) -> list[int]:
        return sorted(set(values))


class SessionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_reason: bool = False
    require_second_factor: bool = False
    hours: SessionHours | None = None
    idle_minutes: Annotated[int, Field(ge=1, le=240)] = 15
    # Days a terminal recording is kept after its session ended.
    recording_days: Annotated[int, Field(ge=1, le=3650)] = 90
    # Whether the Files panel of its terminals may browse and move files.
    file_transfer: bool = False
    # Whether its desktops may share the clipboard, and its RDP desktops a drive.
    desktop_clipboard: bool = False
    desktop_drive: bool = False


def hours_problem(hours: SessionHours) -> HoursProblem | None:
    """What makes valid-looking hours unusable, or None."""
    if not hours.days:
        return "no_days"
    if hours.from_ == hours.to:
        return "same_times"
    try:
        ZoneInfo(hours.time_zone)
    except (ZoneInfoNotFoundError, ValueError):
        return "unknown_time_zone"
    return None


def _local(hours: SessionHours, now: datetime) -> datetime:
    return now.astimezone(ZoneInfo(hours.time_zone))


def local_time(hours: SessionHours, now: datetime) -> str:
    """The clock in the hours' time zone, as HH:MM."""
    return _local(hours, now).strftime("%H:%M")


def allowed_at(hours: SessionHours | None, now: datetime) -> bool:
    """Whether a new session may open at `now`; no hours allow any time."""
    if hours is None:
        return True
    local = _local(hours, now)
    day, clock = local.isoweekday(), local.strftime("%H:%M")
    if hours.from_ < hours.to:
        return day in hours.days and hours.from_ <= clock < hours.to
    previous = (day - 2) % 7 + 1
    return (day in hours.days and clock >= hours.from_) or (previous in hours.days and clock < hours.to)


def policy_of(group: ServerGroup) -> SessionPolicy:
    return SessionPolicy(
        require_reason=group.session_require_reason,
        require_second_factor=group.session_require_second_factor,
        hours=group.session_hours,
        idle_minutes=group.session_idle_minutes,
        recording_days=group.session_recording_days,
        file_transfer=group.session_file_transfer,
        desktop_clipboard=group.session_desktop_clipboard,
        desktop_drive=group.session_desktop_drive,
    )


def apply_policy(group: ServerGroup, policy: SessionPolicy) -> None:
    group.session_require_reason = policy.require_reason
    group.session_require_second_factor = policy.require_second_factor
    group.session_hours = policy.hours.model_dump(by_alias=True) if policy.hours else None
    group.session_idle_minutes = policy.idle_minutes
    group.session_recording_days = policy.recording_days
    group.session_file_transfer = policy.file_transfer
    group.session_desktop_clipboard = policy.desktop_clipboard
    group.session_desktop_drive = policy.desktop_drive


def clean_reason(reason: str | None) -> str | None:
    """The reason trimmed, or None when nothing is left."""
    return (reason or "").strip() or None


def first_refusal(
    *,
    server: Server,
    account: str,
    open_count: int,
    max_open: int,
    policy: SessionPolicy,
    reason: str | None,
    fresh: bool,
    now: datetime,
) -> str | None:
    """Why an attempt to open a terminal is refused, the first check that fails in a fixed order, or None."""
    if server.os != "linux":
        return "not_an_ssh_server"
    if server.host_key is None:
        return "host_key_not_pinned"
    if server.host_key_changed_at is not None:
        return "host_key_changed"
    if account not in server.connection_settings.get("terminal_accounts", []):
        return "account_not_allowed"
    if open_count >= max_open:
        return "too_many_sessions"
    if not allowed_at(policy.hours, now):
        return "outside_allowed_hours"
    if policy.require_reason and clean_reason(reason) is None:
        return "reason_required"
    if policy.require_second_factor and not fresh:
        return "second_factor_required"
    return None
