"""The messages between the processes socket and the logs worker's process feeds over Valkey pub/sub.

A socket asks on REQUESTS to watch a server and gets the worker's answer, with the whole table, on its own viewer
channel; it asks there too for one process's details. Each sample's changes and the feed's end go to every viewer on
the server's feed channel. The worker says it is alive with the logs worker's message (app.logs.protocol.WORKER,
Alive). Valkey carries these messages only: no process table is stored there.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

REQUESTS = "processes:requests"
HEX32 = r"^[0-9a-f]{32}$"


def viewer_channel(socket_id: str) -> str:
    return f"processes:viewer:{socket_id}"


def feed_channel(server_id: UUID) -> str:
    return f"processes:feed:{server_id}"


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


REQUEST: TypeAdapter[WatchRequest | DetailsRequest] = TypeAdapter(
    Annotated[WatchRequest | DetailsRequest, Field(discriminator="type")]
)
TO_VIEWER: TypeAdapter[Table | Refused | Details | DetailsFailed] = TypeAdapter(
    Annotated[Table | Refused | Details | DetailsFailed, Field(discriminator="type")]
)
ON_FEED: TypeAdapter[Changes | Ended] = TypeAdapter(Annotated[Changes | Ended, Field(discriminator="type")])


def encode(message: BaseModel) -> str:
    return message.model_dump_json()
