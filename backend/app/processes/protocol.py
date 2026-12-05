"""The messages between the processes socket and the routes and the logs worker's process hub over Valkey pub/sub.

A socket asks on REQUESTS to watch a server and gets the worker's answer, with the whole table, on its own viewer
channel; it asks there too for one process's details. Each sample's changes and the feed's end go to every viewer on
the server's feed channel. A route asks on REQUESTS too for a listing of a server's units or containers, or a unit's
last log lines, and gets the answer on the request's own listing channel. The worker says it is alive with the logs
worker's message (app.logs.protocol.WORKER, Alive). Valkey carries these messages only: no process table or listing
is stored there.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter, field_validator

from app.processes.listing import LiveContainer, LogLine, Unit, check_unit

REQUESTS = "processes:requests"
HEX32 = r"^[0-9a-f]{32}$"


def viewer_channel(socket_id: str) -> str:
    return f"processes:viewer:{socket_id}"


def feed_channel(server_id: UUID) -> str:
    return f"processes:feed:{server_id}"


def listing_channel(request_id: str) -> str:
    return f"processes:listing:{request_id}"


class WatchRequest(BaseModel):
    type: Literal["watch"]
    socket_id: str = Field(pattern=HEX32)
    request_id: str = Field(pattern=HEX32)
    server_id: UUID


class DetailsRequest(BaseModel):
    type: Literal["details"]
    socket_id: str = Field(pattern=HEX32)
    request_id: str = Field(pattern=HEX32)
    server_id: UUID
    pid: int = Field(ge=1)
    start: int = Field(ge=0)


class ListingRequest(BaseModel):
    type: Literal["listing"]
    request_id: str = Field(pattern=HEX32)
    server_id: UUID
    what: Literal["units", "containers"]


class UnitLinesRequest(BaseModel):
    type: Literal["unit_lines"]
    request_id: str = Field(pattern=HEX32)
    server_id: UUID
    unit: str

    @field_validator("unit")
    @classmethod
    def _unit(cls, value: str) -> str:
        return check_unit(value)


class Table(BaseModel):
    type: Literal["table"]
    request_id: str
    run_id: str
    time: datetime  # when the sample was read
    ctl: int | None  # megoo-ctl's version, None when it did not answer
    hidden: bool
    truncated: bool
    memory_total: int  # bytes
    processes: list[dict]


class Refused(BaseModel):
    type: Literal["refused"]
    request_id: str
    reason: str


class Port(BaseModel):
    address: str
    port: int


class Details(BaseModel):
    type: Literal["details"]
    request_id: str
    pid: int
    start: int
    ports: list[Port] | None
    files: int | None
    read_at: datetime


class DetailsFailed(BaseModel):
    type: Literal["details_failed"]
    request_id: str
    pid: int
    start: int
    reason: str


class Changes(BaseModel):
    type: Literal["changes"]
    time: datetime
    changed: list[dict]
    gone: list[dict]
    truncated: bool


class Ended(BaseModel):
    type: Literal["ended"]
    reason: str


class UnitsListed(BaseModel):
    type: Literal["units_listed"]
    request_id: str
    read_at: datetime
    truncated: bool
    units: list[Unit]


class ContainersListed(BaseModel):
    type: Literal["containers_listed"]
    request_id: str
    read_at: datetime
    clock: float  # the server's seconds since boot
    containers: list[LiveContainer]


class UnitLinesRead(BaseModel):
    type: Literal["unit_lines_read"]
    request_id: str
    read_at: datetime
    lines: list[LogLine]


class ListingFailed(BaseModel):
    type: Literal["listing_failed"]
    request_id: str
    reason: str


REQUEST: TypeAdapter[WatchRequest | DetailsRequest | ListingRequest | UnitLinesRequest] = TypeAdapter(
    Annotated[WatchRequest | DetailsRequest | ListingRequest | UnitLinesRequest, Field(discriminator="type")]
)
TO_VIEWER: TypeAdapter[Table | Refused | Details | DetailsFailed] = TypeAdapter(
    Annotated[Table | Refused | Details | DetailsFailed, Field(discriminator="type")]
)
ON_FEED: TypeAdapter[Changes | Ended] = TypeAdapter(Annotated[Changes | Ended, Field(discriminator="type")])
LISTING: TypeAdapter[UnitsListed | ContainersListed | UnitLinesRead | ListingFailed] = TypeAdapter(
    Annotated[UnitsListed | ContainersListed | UnitLinesRead | ListingFailed, Field(discriminator="type")]
)


def encode(message: BaseModel) -> str:
    return message.model_dump_json()
