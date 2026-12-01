"""The request and response bodies of a server's desktop accounts and of its desktop access. A password goes in and
never comes out."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator

from app.desktop.params import Protocol
from app.remote.policy import SessionHours


def _plain(value: str) -> str:
    """Refuses a control character, which guacd's parameters cannot carry, and a backslash, which separates a
    domain from a user name in the account's label."""
    if not value.isprintable() or "\\" in value:
        raise ValueError("no control characters and no backslash")
    return value


Username = Annotated[str, StringConstraints(min_length=1, max_length=104), AfterValidator(_plain)]
Domain = Annotated[str, StringConstraints(min_length=1, max_length=64), AfterValidator(_plain)]
Password = Annotated[SecretStr, Field(min_length=1, max_length=256)]


class DesktopAccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # None only for a VNC password without a user name.
    username: Username | None = None
    domain: Domain | None = None
    password: Password


class DesktopAccountPatch(BaseModel):
    """Only the fields sent change. A user name or a domain may be cleared with null; a password may not."""

    model_config = ConfigDict(extra="forbid")

    username: Username | None = None
    domain: Domain | None = None
    password: Password | None = None

    @field_validator("password", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("a password may be left out, not cleared")
        return value


class DesktopAccountOut(BaseModel):
    id: UUID
    username: str | None
    domain: str | None
    label: str
    created_at: datetime
    updated_at: datetime


class DesktopAccountChoice(BaseModel):
    """An account as the connect dialog offers it."""

    id: UUID
    label: str


class DesktopAccessOut(BaseModel):
    """What a person needs to open a desktop on a server: its protocol, the accounts it may sign in with, the group's
    policy and whether the clipboard and the drive are shared."""

    protocol: Protocol
    accounts: list[DesktopAccountChoice]
    require_reason: bool
    require_second_factor: bool
    # Until when this browser's last code for the group holds, or None.
    second_factor_fresh_until: datetime | None
    hours: SessionHours | None
    hours_allow_now: bool
    # The clock in the hours' time zone, HH:MM; None without hours.
    local_time: str | None
    idle_minutes: int
    clipboard: bool
    # Only an RDP desktop shares a drive.
    drive: bool
