"""The request and response bodies of /api/servers, and the rules a server's fields follow."""

import ipaddress
import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.inventory.schemas import _none_if_empty

NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
TAG_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,31}$"
HOST_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
HOSTNAME_PATTERN = rf"^{HOST_LABEL}(\.{HOST_LABEL})*\.?$"
MAX_TAGS = 20
DEFAULT_USERNAME = "megoo"
Os = Literal["linux", "windows"]
HostKeyState = Literal["not_pinned", "pinned", "changed"]
MonitoringState = Literal["reachable", "unreachable", "not_monitored"]


def clean_address(value: str) -> str:
    """An IPv4 or IPv6 address in its canonical text, or a host name of at most 253 characters; lowercase."""
    value = value.strip().lower()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if not 1 <= len(value) <= 253 or not re.fullmatch(HOSTNAME_PATTERN, value):
        raise ValueError("not an IP address or a host name")
    return value


def clean_tags(values: list[str]) -> list[str]:
    """Trimmed, lowercased, deduplicated and sorted; each one matches TAG_PATTERN; at most MAX_TAGS."""
    tags = sorted({v.strip().lower() for v in values})
    for tag in tags:
        if not re.fullmatch(TAG_PATTERN, tag):
            raise ValueError(f"{tag!r} is not a tag")
    if len(tags) > MAX_TAGS:
        raise ValueError(f"at most {MAX_TAGS} tags")
    return tags


ServerName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=NAME_PATTERN)]
Address = Annotated[str, AfterValidator(clean_address)]
Port = Annotated[int, Field(ge=1, le=65535)]
Role = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]
Tags = Annotated[list[str], AfterValidator(clean_tags)]
# Seconds between two samples of the collector.
MetricsInterval = Annotated[int, Field(ge=1, le=10)]
Username = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^\S+$")
]
# An account a terminal may sign in as: a lowercase Linux user name.
TerminalAccount = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z_][a-z0-9_.-]{0,31}$")]
MAX_TERMINAL_ACCOUNTS = 8


class ConnectionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: Username = DEFAULT_USERNAME
    # In the order the person chose; a row stored without the key has none.
    terminal_accounts: list[TerminalAccount] = Field(default=[], max_length=MAX_TERMINAL_ACCOUNTS)
    # The port of the server's VNC desktop: Linux servers only. None offers no desktop.
    vnc_port: Port | None = None
    # The account approved commands run as, signed in with the commands key; None runs them as the login account.
    command_account: TerminalAccount | None = None

    @field_validator("command_account", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _command_account_is_its_own(self) -> "ConnectionSettings":
        if self.command_account == "root":
            raise ValueError("commands may not run as root")
        if self.command_account == self.username:
            raise ValueError("the command account may not be the login account")
        return self

    @field_validator("username")
    @classmethod
    def _not_root(cls, value: str) -> str:
        if value == "root":
            raise ValueError("the login account may not be root")
        return value

    @field_validator("terminal_accounts")
    @classmethod
    def _no_root_nor_duplicates(cls, values: list[str]) -> list[str]:
        if "root" in values:
            raise ValueError("a terminal may not sign in as root")
        if len(set(values)) != len(values):
            raise ValueError("an account is listed twice")
        return values


class ServerIn(BaseModel):
    name: ServerName
    address: Address
    group_id: UUID
    os: Os
    port: Port
    # An empty role is stored as none.
    role: Role | None = None
    tags: Tags = []
    connection_settings: ConnectionSettings = ConnectionSettings()
    metrics_interval_seconds: MetricsInterval = 5

    _role = field_validator("role")(_none_if_empty)

    @model_validator(mode="after")
    def _vnc_only_on_linux(self) -> "ServerIn":
        if self.os == "windows" and self.connection_settings.vnc_port is not None:
            raise ValueError("vnc_port is for Linux servers only")
        return self


class ServerPatch(BaseModel):
    """Only the fields sent change (model_fields_set). Only role may be sent as null."""

    name: ServerName | None = None
    address: Address | None = None
    group_id: UUID | None = None
    os: Os | None = None
    port: Port | None = None
    role: Role | None = None
    tags: Tags | None = None
    connection_settings: ConnectionSettings | None = None
    metrics_interval_seconds: MetricsInterval | None = None

    _role = field_validator("role")(_none_if_empty)

    @field_validator("name", "address", "group_id", "os", "port", "tags", "connection_settings", "metrics_interval_seconds")
    @classmethod
    def _not_null(cls, value):
        if value is None:
            raise ValueError("may not be null")
        return value


class HostKeyOffer(BaseModel):
    fingerprint: str
    type: str
    at: datetime


class CertificateOut(BaseModel):
    """What a pinned certificate says of itself."""

    subject: str
    not_after: datetime


class Monitoring(BaseModel):
    """What the collector last saw of the server."""

    state: MonitoringState
    reason: str | None
    since: datetime
    last_sample_at: datetime | None


class ServerOut(BaseModel):
    id: UUID
    name: str
    address: str
    port: int
    os: Os
    role: str | None
    tags: list[str]
    group_id: UUID
    group_name: str
    connection_settings: ConnectionSettings
    host_key: str | None
    host_key_state: HostKeyState
    host_key_fingerprint: str | None
    host_key_type: str | None
    host_key_pinned_at: datetime | None
    host_key_changed_at: datetime | None
    # Only in the state "changed", and only when the presented key could be read.
    host_key_offered: HostKeyOffer | None
    metrics_interval_seconds: int
    # None until the collector wrote a state for the server.
    monitoring: Monitoring | None
    created_at: datetime
    updated_at: datetime
    # Whether the person may edit, move and remove it.
    can_manage: bool
    # Whether the person may test the connection: a Linux server and Connect SSH in its group.
    can_connect: bool
    # Whether the person may follow its logs: a Linux server and View logs in its group.
    can_view_logs: bool
    # Whether the person may watch its processes: a Linux server and View processes in its group.
    can_view_processes: bool
    # Whether the person may act on its processes: a Linux server and Manage processes in its group.
    can_manage_processes: bool
    # Whether the person may act on its units and containers: a Linux server and Manage services and containers in
    # its group.
    can_manage_services: bool
    # The desktop the server offers: RDP on Windows, VNC on Linux with a VNC port, else None.
    desktop_protocol: Literal["rdp", "vnc"] | None
    desktop_account_count: int
    # Whether the person may open its desktop: it offers one and they hold Connect desktop in its group.
    can_connect_desktop: bool
    # Only for a pinned certificate (a Windows server).
    certificate: CertificateOut | None
