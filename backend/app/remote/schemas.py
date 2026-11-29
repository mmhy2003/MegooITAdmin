"""The request and response bodies of the remote access routes."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.remote.policy import SessionHours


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
