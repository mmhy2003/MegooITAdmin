"""WS /api/ws/processes: the live process table of one server, through the logs worker's process hub.

Browser to backend, each message at most 1 kB:
    {"type":"watch","server_id"}: watch this server's table. Another server than the one watched replaces it; the same
        one asks the worker again for the whole table.
    {"type":"hold"}: stop receiving the table (a hidden browser tab); the socket stays open and a watch resumes.
    {"type":"active"}: the person did something in the Processes tab.
    {"type":"details","pid","start"}: the open ports and open file count of one process of the watched server. One
        request is in flight at a time: one asked meanwhile waits, and a later one replaces it.
Backend to browser:
    {"type":"watching","server_id","time","ctl","hidden","require_reason","truncated","memory_total","processes"}: the
        whole table, after each accepted watch. require_reason is the group's "Require a reason" switch.
    {"type":"changes","time","changed","gone","truncated"}: every sample's changes after that table.
    {"type":"details",...} or {"type":"details_failed","pid","start","reason"}: the answer to a details request;
        "not_watching" when no table is being received.
    {"type":"refused","reason"}: the watch is refused: "not_found" when the server is gone or hidden, "forbidden"
        without View processes, or the worker's refusal.
    {"type":"stopped","reason"}: the table stopped; the socket stays open. The worker's end reasons, "idle" when the
        person did nothing in the tab for PROCESS_VIEW_IDLE_MINUTES, "forbidden" or "not_found" when the recheck finds
        View processes lost or the server gone or hidden, "worker_unavailable" when no worker answers the watch within
        5 seconds or says it is alive within 15 seconds, and "worker_restarted" when another run of the worker speaks.
    {"type":"error","detail":"invalid_message"} for any other message. The socket stays open.
Close codes:
    4401 not signed in, at the handshake or at a recheck every 30 seconds; 1013 the browser reads too slowly (a
    queue of 1,000 messages is full); 1011 Valkey cannot be reached, or an audit event cannot be recorded. A foreign
    Origin is refused with 403.

The socket subscribes to the server's feed channel, and waits for Valkey's confirmation, before it asks the worker on
REQUESTS: changes that arrive before the worker's table are held, and after the table only those read later than it
are sent, so the browser misses no change.

Audit: processes.view_opened at the first accepted watch of a server, recorded before the worker is asked, and
processes.view_closed with {duration_seconds, watched_seconds, reason} when another server is watched ("left"), when
the recheck finds a lost right ("forbidden" or "not_found"), or when the socket closes ("signed_out" after 4401, "left"
otherwise). watched_seconds counts the time the table was received. hold, idle, the worker's end and a later watch of
the same server add no events.

Per socket: one Valkey subscription and a bounded queue, and tasks in one TaskGroup: the reader (client messages),
the pump (Valkey to the queue), the sender (the queue to the browser), the recheck and the watch (idle, and a worker
that no longer says it is alive). When one ends, the others are cancelled and the socket closes.
"""

import asyncio
import logging
import time
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select
from valkey.asyncio import Valkey
from valkey.asyncio.client import PubSub
from valkey.exceptions import ValkeyError

from app.access.actions import ACCESS_DENIED
from app.access.permissions import Permission
from app.access.servers import record_hidden
from app.audit import Event, Result, Target, record_alone, source_of
from app.auth.service import actor_of
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.valkey import valkey_client
from app.inventory.models import Server, ServerGroup
from app.logs.protocol import WORKER, Alive
from app.processes.audit import PROCESSES_VIEW_CLOSED, PROCESSES_VIEW_OPENED
from app.processes.protocol import (
    ON_FEED,
    REQUESTS,
    TO_VIEWER,
    Changes,
    Details,
    DetailsFailed,
    DetailsRequest,
    Ended,
    Refused,
    Table,
    WatchRequest,
    encode,
    feed_channel,
    viewer_channel,
)

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTE = "WS /api/ws/processes"
MAX_MESSAGE_BYTES = 1024
QUEUE_LIMIT = 1000
RECHECK_EVERY = 30.0
OPEN_TIMEOUT = 5.0
ALIVE_TIMEOUT = 15.0
WATCH_EVERY = 0.5
SLOW_CLOSE = 1013
VALKEY_CLOSE = 1011
INVALID = {"type": "error", "detail": "invalid_message"}
FEED_PREFIX = "processes:feed:"


def idle_after() -> float:
    """Seconds without activity after which a socket's table stops."""
    return get_settings().process_view_idle_minutes * 60.0


class WatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["watch"]
    server_id: uuid.UUID


class HoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["hold"]


class ActiveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["active"]


class DetailsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["details"]
    pid: int = Field(ge=1)
    start: int = Field(ge=0)


CLIENT: TypeAdapter[WatchIn | HoldIn | ActiveIn | DetailsIn] = TypeAdapter(
    Annotated[WatchIn | HoldIn | ActiveIn | DetailsIn, Field(discriminator="type")]
)


class _Closed(Exception):
    """Ends the socket's tasks. A code is sent to the browser; None when the browser has gone."""

    def __init__(self, code: int | None = None) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class _Pair:
    """The server this socket watches, from its view_opened event until its view_closed one."""

    server_id: uuid.UUID
    server_name: str
    group_id: uuid.UUID
    opened_at: float
    watched: float = 0.0  # seconds the table was received, before receiving_since
    receiving_since: float | None = None  # while subscribed to the feed channel

    def watched_seconds(self, now: float) -> float:
        return self.watched + (now - self.receiving_since if self.receiving_since is not None else 0.0)


@dataclass
class _Feed:
    """The subscription to the watched server's feed channel: waiting for the worker's table, then live."""

    server_id: uuid.UUID
    request_id: str
    reply: asyncio.Future
    state: Literal["waiting", "live"] = "waiting"
    # The feed's messages that arrived before the table.
    held: list[Changes | Ended] = field(default_factory=list)
    table_time: datetime | None = None


class _Channels:
    """The socket's one Valkey subscription. subscribe() returns once Valkey confirmed it; the pump reads the
    confirmations and hands them over with confirmed()."""

    def __init__(self, pubsub: PubSub) -> None:
        self.pubsub = pubsub
        self._waiting: dict[str, asyncio.Future] = {}

    async def subscribe(self, channel: str) -> None:
        confirmed = asyncio.get_running_loop().create_future()
        self._waiting[channel] = confirmed
        await self.pubsub.subscribe(channel)
        try:
            await asyncio.wait_for(confirmed, OPEN_TIMEOUT)
        except TimeoutError:
            logger.warning("Closed a processes socket, Valkey did not confirm a subscription")
            raise _Closed(VALKEY_CLOSE) from None
        finally:
            self._waiting.pop(channel, None)

    def confirmed(self, channel: str) -> None:
        waiting = self._waiting.get(channel)
        if waiting is not None and not waiting.done():
            waiting.set_result(None)

    async def unsubscribe(self, channel: str) -> None:
        await self.pubsub.unsubscribe(channel)


@dataclass
class _Socket:
    websocket: WebSocket
    signed: SocketSession
    client: Valkey
    channels: _Channels
    queue: asyncio.Queue
    socket_id: str
    pair: _Pair | None = None
    feed: _Feed | None = None
    # The details request waiting for the worker's answer, and the one asked meanwhile.
    asking: DetailsRequest | None = None
    next_asked: DetailsIn | None = None
    # The servers already given an access.denied event on this socket.
    recorded: set[uuid.UUID] = field(default_factory=set)
    run_id: str | None = None
    last_active: float = field(default_factory=time.monotonic)
    last_alive: float = field(default_factory=time.monotonic)
    # A view_closed event not recorded yet: a socket that closes while it is being recorded records it when it closes.
    unrecorded: list[Event] = field(default_factory=list)
    # A watch reads and replaces the pair and the feed while the pump runs.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def enqueue(self, message: dict) -> None:
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            raise _Closed(SLOW_CLOSE) from None


async def _send(websocket: WebSocket, message: dict) -> None:
    await websocket.send_json(message)


async def _close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code)
    except (RuntimeError, WebSocketDisconnect):  # already closed, or the browser has gone
        pass


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


async def _record(event: Event) -> None:
    """Records the event on its own. A failure closes the socket with 1011, as it answers 500 elsewhere."""
    try:
        await record_alone(event)
    except Exception:
        logger.exception("Closed a processes socket, the audit event %s cannot be recorded", event.action)
        raise _Closed(VALKEY_CLOSE) from None


def _event(socket: _Socket, action: str, server: tuple[uuid.UUID, str, uuid.UUID], detail: dict | None,
           result: Result = Result.SUCCESS) -> Event:
    server_id, name, group_id = server
    return Event(
        action=action,
        actor=actor_of(socket.signed.user),
        result=result,
        target=Target(type="server", id=str(server_id), name=name),
        context={"server_group_id": str(group_id)},
        result_detail=detail,
        source=source_of(socket.websocket, auth_method="password", mfa=True),
    )


def view_closed(socket: _Socket, reason: str) -> list[Event]:
    """Ends the socket's pair, if any, as a view_closed event kept in socket.unrecorded. No await in between, so that
    no pair goes unrecorded."""
    pair, socket.pair = socket.pair, None
    if pair is None:
        return []
    now = time.monotonic()
    # Whole seconds: an audit event holds no floats.
    detail = {"duration_seconds": round(now - pair.opened_at), "watched_seconds": round(pair.watched_seconds(now)),
              "reason": reason}
    event = _event(socket, PROCESSES_VIEW_CLOSED, (pair.server_id, pair.server_name, pair.group_id), detail)
    socket.unrecorded.append(event)
    return [event]


async def _record_closed(socket: _Socket, events: list[Event]) -> None:
    for event in events:
        await _record(event)
        socket.unrecorded = [other for other in socket.unrecorded if other is not event]


async def _leave(socket: _Socket) -> None:
    """Stops receiving the feed: unsubscribes, stops the watched clock and forgets the details asked."""
    feed, socket.feed = socket.feed, None
    socket.asking = socket.next_asked = None
    pair = socket.pair
    if pair is not None and pair.receiving_since is not None:
        pair.watched += time.monotonic() - pair.receiving_since
        pair.receiving_since = None
    if feed is not None:
        await socket.channels.unsubscribe(feed_channel(feed.server_id))


async def _stop(socket: _Socket, reason: str) -> None:
    """Tells the browser that the table stopped, and stops receiving it. Nothing when it is not received."""
    if socket.feed is None:
        return
    socket.enqueue({"type": "stopped", "reason": reason})
    await _leave(socket)


def _translate(socket: _Socket, feed: _Feed, message: Changes | Ended) -> Ended | None:
    """Enqueues the changes read after the table. An end is returned for the caller to stop the feed."""
    match message:
        case Changes():
            if feed.table_time is None or message.time > feed.table_time:
                socket.enqueue(message.model_dump(mode="json"))
        case Ended():
            return message
    return None


def _go_live(socket: _Socket, feed: _Feed, table: Table, require_reason: bool) -> Ended | None:
    """Enqueues the table, then the held changes after it. No await, so no live message comes in between."""
    socket.enqueue(
        {"type": "watching", "server_id": str(feed.server_id), "require_reason": require_reason}
        | table.model_dump(mode="json", include={"time", "ctl", "hidden", "truncated", "memory_total", "processes"})
    )
    feed.table_time = table.time
    feed.state = "live"
    socket.run_id = table.run_id
    held, feed.held = feed.held, []
    for message in held:
        ended = _translate(socket, feed, message)
        if ended is not None:
            return ended
    return None


async def _server(server_id: uuid.UUID) -> tuple[uuid.UUID, str, uuid.UUID, bool] | None:
    """The server's id, name, group and the group's "Require a reason" switch, or None when it does not exist."""
    async with SessionLocal() as db:
        query = (
            select(Server.id, Server.name, Server.server_group_id, ServerGroup.session_require_reason)
            .join(ServerGroup, ServerGroup.id == Server.server_group_id)
            .where(Server.id == server_id)
        )
        row = (await db.execute(query)).one_or_none()
    return None if row is None else (row[0], row[1], row[2], row[3])


async def _refusal(socket: _Socket, server_id: uuid.UUID) -> tuple[tuple[uuid.UUID, str, uuid.UUID], bool] | str:
    """The server and its require_reason when the person may watch it, else the reason. Records an access.denied once
    per socket and server."""
    found = await _server(server_id)
    access = socket.signed.access
    if found is None or not access.sees(found[2]):
        if found is not None and found[0] not in socket.recorded:
            socket.recorded.add(found[0])
            try:
                await record_hidden(socket.websocket, socket.signed.user, ROUTE, [found[0]])
            except Exception:
                logger.exception("Closed a processes socket, an access.denied event cannot be recorded")
                raise _Closed(VALKEY_CLOSE) from None
        return "not_found"
    server = (found[0], found[1], found[2])
    if not access.allows(Permission.VIEW_PROCESSES, found[2]):
        if found[0] not in socket.recorded:
            socket.recorded.add(found[0])
            await _record(_event(socket, ACCESS_DENIED, server, {"required": "view_processes", "route": ROUTE},
                                 Result.FAILURE))
        return "forbidden"
    return server, found[3]


async def _watch_server(socket: _Socket, asked: WatchIn) -> None:
    async with socket.lock:
        socket.last_active = time.monotonic()
        checked = await _refusal(socket, asked.server_id)
        if isinstance(checked, str):
            socket.enqueue({"type": "refused", "reason": checked})
            return
        server, require_reason = checked
        server_id = server[0]

        if socket.pair is None or socket.pair.server_id != server_id:
            await _leave(socket)
            await _record_closed(socket, view_closed(socket, "left"))
            # Recorded before anything is asked of the worker: if it cannot be recorded, nothing is shown.
            await _record(_event(socket, PROCESSES_VIEW_OPENED, server, None))
            socket.pair = _Pair(server_id=server_id, server_name=server[1], group_id=server[2],
                                opened_at=time.monotonic())
        pair = socket.pair
        if socket.feed is None:
            await socket.channels.subscribe(feed_channel(server_id))
            pair.receiving_since = time.monotonic()
        feed = _Feed(server_id=server_id, request_id=uuid.uuid4().hex,
                     reply=asyncio.get_running_loop().create_future())
        # Watched again while received: the old request's answer is ignored, the changes after the new table follow it.
        socket.feed = feed
        socket.asking = socket.next_asked = None

        request = WatchRequest(type="watch", socket_id=socket.socket_id, request_id=feed.request_id,
                               server_id=server_id)
        if await socket.client.publish(REQUESTS, encode(request)):
            try:
                await asyncio.wait_for(asyncio.shield(feed.reply), OPEN_TIMEOUT)
            except TimeoutError:
                pass
        if socket.feed is not feed:
            return
        if not feed.reply.done():  # no worker heard the request, or it did not answer in time
            await _stop(socket, "worker_unavailable")
            return
        reply = feed.reply.result()
        if isinstance(reply, Refused):
            socket.enqueue({"type": "refused", "reason": reply.reason})
            await _leave(socket)
            return
        ended = _go_live(socket, feed, reply, require_reason)
        if ended is not None:
            await _stop(socket, ended.reason)


async def _ask_details(socket: _Socket, asked: DetailsIn) -> None:
    """Asks the worker for one process's details, or keeps the request until the one in flight is answered."""
    socket.last_active = time.monotonic()
    feed = socket.feed
    if feed is None or feed.state != "live":
        socket.enqueue({"type": "details_failed", "pid": asked.pid, "start": asked.start, "reason": "not_watching"})
        return
    if socket.asking is not None:
        socket.next_asked = asked
        return
    request = DetailsRequest(type="details", socket_id=socket.socket_id, request_id=uuid.uuid4().hex,
                             server_id=feed.server_id, pid=asked.pid, start=asked.start)
    socket.asking = request
    if not await socket.client.publish(REQUESTS, encode(request)) and socket.asking is request:
        socket.asking = None
        socket.enqueue({"type": "details_failed", "pid": asked.pid, "start": asked.start,
                        "reason": "worker_unavailable"})


async def _reader(socket: _Socket) -> None:
    while True:
        try:
            text = await socket.websocket.receive_text()
        except WebSocketDisconnect:
            raise _Closed() from None
        if len(text.encode()) > MAX_MESSAGE_BYTES:
            socket.enqueue(INVALID)
            continue
        try:
            asked = CLIENT.validate_json(text)
        except ValidationError:
            socket.enqueue(INVALID)
            continue
        match asked:
            case ActiveIn():
                socket.last_active = time.monotonic()
            case HoldIn():
                async with socket.lock:
                    await _leave(socket)
            case DetailsIn():
                async with socket.lock:
                    await _ask_details(socket, asked)
            case WatchIn():
                await _watch_server(socket, asked)


async def _answered(socket: _Socket, answer: Table | Refused | Details | DetailsFailed) -> None:
    match answer:
        case Table() | Refused():
            feed = socket.feed
            if feed is not None and feed.request_id == answer.request_id and not feed.reply.done():
                feed.reply.set_result(answer)
        case Details() | DetailsFailed():
            if socket.asking is None or socket.asking.request_id != answer.request_id:
                return
            socket.asking = None
            socket.enqueue(answer.model_dump(mode="json", exclude={"request_id"}))
            asked, socket.next_asked = socket.next_asked, None
            if asked is not None:
                await _ask_details(socket, asked)


async def _on_feed(socket: _Socket, server_id: str, message: Changes | Ended) -> None:
    feed = socket.feed
    if feed is None or str(feed.server_id) != server_id:  # published before an unsubscribe, arriving after it
        return
    if feed.state == "waiting":
        feed.held.append(message)
        if len(feed.held) > QUEUE_LIMIT:
            raise _Closed(SLOW_CLOSE)
        return
    ended = _translate(socket, feed, message)
    if ended is not None:
        await _stop(socket, ended.reason)


async def _alive(socket: _Socket, alive: Alive) -> None:
    """The worker says it is alive. Another run than the one that sent the table has no feed for it: it stops."""
    socket.last_alive = time.monotonic()
    if socket.run_id is None:
        socket.run_id = alive.run_id
    elif alive.run_id != socket.run_id:
        socket.run_id = alive.run_id
        if socket.feed is not None and socket.feed.state == "live":
            await _stop(socket, "worker_restarted")


async def _pump(socket: _Socket) -> None:
    viewer = viewer_channel(socket.socket_id)
    while True:
        message = await socket.channels.pubsub.get_message(ignore_subscribe_messages=False, timeout=1.0)
        if message is None:
            continue
        channel = _text(message["channel"])
        if message["type"] == "subscribe":
            socket.channels.confirmed(channel)
            continue
        if message["type"] != "message":
            continue
        try:
            if channel == WORKER:
                await _alive(socket, Alive.model_validate_json(message["data"]))
            elif channel == viewer:
                await _answered(socket, TO_VIEWER.validate_json(message["data"]))
            elif channel.startswith(FEED_PREFIX):
                await _on_feed(socket, channel.removeprefix(FEED_PREFIX), ON_FEED.validate_json(message["data"]))
        except ValidationError as error:
            logger.warning("Skipped a message on %s: %s", channel, error.errors(include_input=False))


async def _sender(socket: _Socket) -> None:
    while True:
        message = await socket.queue.get()
        try:
            await _send(socket.websocket, message)
        except WebSocketDisconnect:
            raise _Closed() from None


async def _recheck(socket: _Socket) -> None:
    while True:
        await asyncio.sleep(RECHECK_EVERY)
        fresh = await recheck(socket.signed)
        if fresh is None:
            raise _Closed(NOT_SIGNED_IN_CLOSE)
        async with socket.lock:
            socket.signed = fresh
            if socket.pair is None:
                continue
            found = await _server(socket.pair.server_id)
            if found is None or not fresh.access.sees(found[2]):
                reason = "not_found"
            elif not fresh.access.allows(Permission.VIEW_PROCESSES, found[2]):
                reason = "forbidden"
            else:
                socket.pair.group_id = found[2]
                continue
            socket.enqueue({"type": "stopped", "reason": reason})
            await _leave(socket)
            await _record_closed(socket, view_closed(socket, reason))


async def _watch(socket: _Socket) -> None:
    while True:
        await asyncio.sleep(WATCH_EVERY)
        if socket.feed is None:
            continue
        async with socket.lock:
            now = time.monotonic()
            if now - socket.last_active >= idle_after():
                await _stop(socket, "idle")
            elif now - socket.last_alive >= ALIVE_TIMEOUT:
                await _stop(socket, "worker_unavailable")


async def _serve(socket: _Socket) -> int | None:
    """Runs the socket's tasks until one ends it, and returns the close code to send."""
    code = None
    try:
        async with asyncio.TaskGroup() as group:
            for task in (_reader, _pump, _sender, _recheck, _watch):
                group.create_task(task(socket))
    except* _Closed as closed:
        code = closed.exceptions[0].code
    except* (ValkeyError, OSError) as failed:
        logger.warning("Closed a processes socket, Valkey failed: %s", failed.exceptions[0])
        code = VALKEY_CLOSE
    return code


async def _listening(pubsub: PubSub, *channels: str) -> None:
    """Subscribes and returns once Valkey confirmed every channel."""
    await pubsub.subscribe(*channels)
    confirmed = 0
    while confirmed < len(channels):
        message = await pubsub.get_message(timeout=OPEN_TIMEOUT)
        if message is None:
            raise TimeoutError("Valkey did not confirm the subscription")
        if message["type"] == "subscribe":
            confirmed += 1


@router.websocket("/ws/processes")
@signed_in_socket
async def processes_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """The live process table of one server the person may view (see the module's docstring)."""
    socket_id = uuid.uuid4().hex
    client = valkey_client()
    async with AsyncExitStack() as stack:
        stack.push_async_callback(client.aclose)
        pubsub = client.pubsub()
        stack.push_async_callback(pubsub.aclose)
        try:
            await _listening(pubsub, viewer_channel(socket_id), WORKER)
        except (ValkeyError, OSError, TimeoutError) as error:
            logger.warning("Closed a processes socket, Valkey cannot be reached: %s", error)
            code = VALKEY_CLOSE
            socket = None
        else:
            socket = _Socket(websocket, signed, client, _Channels(pubsub), asyncio.Queue(QUEUE_LIMIT), socket_id)
            code = await _serve(socket)
        if code is not None:
            await _close(websocket, code)
        if socket is not None:
            # The pubsub closes with the socket, so the pair is only recorded closed.
            view_closed(socket, "signed_out" if code == NOT_SIGNED_IN_CLOSE else "left")
            try:
                await _record_closed(socket, list(socket.unrecorded))
            except _Closed:  # logged by _record; the socket is closed already
                pass
