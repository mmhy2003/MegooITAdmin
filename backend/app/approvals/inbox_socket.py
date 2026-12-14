"""WS /api/ws/approvals: the sidebar number and the inbox's stamp of one signed-in person.

Browser to backend: nothing. Anything the browser sends is discarded.
Backend to browser:
    {"type":"inbox","count","stamp"}: count is the number of proposals the person may approve now, and stamp a short
        opaque text that differs whenever the person's waiting proposals differ (views.inbox_state). It is sent on
        connect, and afterwards only when the count or the stamp changed.
Close codes:
    4401 not signed in, at the handshake or at a recheck every 30 seconds; 1013 the browser reads too slowly (a queue
    of 100 messages is full); 1011 the database cannot be read. A foreign Origin is refused with 403.

The socket reads the person's inbox from the database: every TICK seconds, half a second after the next expiry of a
waiting proposal, at each recheck, and at once when the inbox channel (app.approvals.inbox_live) says "changed". A
hint lost on the channel costs a later look. When Valkey is not set or cannot be reached, the ticks alone serve the
socket.

Per socket: one Valkey subscription, to the inbox channel, and a bounded queue, and tasks in one TaskGroup: the reader
(which discards the browser's messages and notices it going), the pump (Valkey), the ticker (the reads), the sender
(the queue to the browser) and the recheck. When one ends the socket, the others are cancelled and the socket closes.
Logs name outcomes and error classes, never proposals or numbers.
"""

import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.exc import SQLAlchemyError
from valkey.asyncio import Valkey
from valkey.asyncio.client import PubSub
from valkey.exceptions import ValkeyError

from app.approvals import inbox_live, views
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.db import SessionLocal
from app.core.valkey import valkey_client

logger = logging.getLogger(__name__)
router = APIRouter()

QUEUE_LIMIT = 100
RECHECK_EVERY = 30.0
TICK = 15.0
# A read this long after the next expiry finds the proposal lapsed.
AFTER_EXPIRY = 0.5
OPEN_TIMEOUT = 5.0
SLOW_CLOSE = 1013
DATABASE_CLOSE = 1011


class _Closed(Exception):
    """Ends the socket's tasks. A code is sent to the browser; None when the browser has gone."""

    def __init__(self, code: int | None = None) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class _Socket:
    websocket: WebSocket
    signed: SocketSession
    pubsub: PubSub | None
    queue: asyncio.Queue
    sent: tuple[int, str] | None = None  # the count and stamp last sent
    next_expiry: datetime | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    # The ticker and the recheck read in turn.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def enqueue(self, message: dict) -> None:
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            raise _Closed(SLOW_CLOSE) from None


async def _close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code)
    except (RuntimeError, WebSocketDisconnect):  # already closed, or the browser has gone
        pass


async def _read(socket: _Socket) -> None:
    """Reads the person's inbox and enqueues it when it differs from what was last sent. The caller holds the lock."""
    try:
        async with SessionLocal() as db:
            state = await views.inbox_state(db, socket.signed.access)
    except (SQLAlchemyError, OSError) as error:
        logger.warning("Closed an inbox socket, the database failed (%s)", type(error).__name__)
        raise _Closed(DATABASE_CLOSE) from None
    socket.next_expiry = state.next_expiry
    if (state.count, state.stamp) != socket.sent:
        socket.enqueue({"type": "inbox", "count": state.count, "stamp": state.stamp})
        socket.sent = (state.count, state.stamp)


def _wait(socket: _Socket) -> float:
    """Seconds until the next read: a tick, or just after the next expiry when that comes first."""
    if socket.next_expiry is None:
        return TICK
    until = (socket.next_expiry - datetime.now(UTC)).total_seconds() + AFTER_EXPIRY
    return max(0.0, min(TICK, until))


async def _reader(socket: _Socket) -> None:
    while True:
        message = await socket.websocket.receive()
        if message["type"] == "websocket.disconnect":
            raise _Closed()


async def _pump(socket: _Socket, pubsub: PubSub) -> None:
    """Valkey to the socket: a hint wakes the ticker. On a Valkey error the socket goes on with the ticks alone."""
    try:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message is None or message["type"] != "message":
                continue
            if inbox_live.decode(message["data"]) is not None:
                socket.wake.set()
    except (ValkeyError, OSError) as error:
        # The error's message can hold the URL: its class only.
        logger.warning("An inbox socket lost Valkey (%s); it reads on ticks", type(error).__name__)


async def _ticker(socket: _Socket) -> None:
    """Reads at once, for the state on connect, then on each hint, tick or expiry."""
    while True:
        socket.wake.clear()
        async with socket.lock:
            await _read(socket)
        try:
            await asyncio.wait_for(socket.wake.wait(), _wait(socket))
        except TimeoutError:
            pass


async def _sender(socket: _Socket) -> None:
    while True:
        message = await socket.queue.get()
        try:
            await socket.websocket.send_json(message)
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
            await _read(socket)


async def _serve(socket: _Socket) -> int | None:
    """Runs the socket's tasks until one ends it, and returns the close code to send."""
    code = None
    try:
        async with asyncio.TaskGroup() as group:
            for task in (_reader, _ticker, _sender, _recheck):
                group.create_task(task(socket))
            if socket.pubsub is not None:
                group.create_task(_pump(socket, socket.pubsub))
    except* _Closed as closed:
        code = closed.exceptions[0].code
    return code


async def _subscribed(pubsub: PubSub) -> None:
    """Returns once Valkey confirmed the subscription, so no hint falls between it and the first read."""
    while True:
        message = await pubsub.get_message(timeout=1.0)
        if message is not None and message["type"] == "subscribe":
            return


async def _connected(stack: AsyncExitStack) -> PubSub | None:
    """A pubsub subscribed to the inbox channel, closed with the stack, or None when Valkey is not set or cannot be
    reached."""
    try:
        client: Valkey = valkey_client()
    except RuntimeError as error:
        logger.warning("An inbox socket reads on ticks only, Valkey is not set (%s)", type(error).__name__)
        return None
    stack.push_async_callback(client.aclose)
    pubsub = client.pubsub()
    stack.push_async_callback(pubsub.aclose)
    try:
        await asyncio.wait_for(pubsub.subscribe(inbox_live.CHANNEL), OPEN_TIMEOUT)
        await asyncio.wait_for(_subscribed(pubsub), OPEN_TIMEOUT)
    except (ValkeyError, OSError, TimeoutError) as error:
        logger.warning("An inbox socket reads on ticks only, Valkey cannot be reached (%s)", type(error).__name__)
        return None
    return pubsub


@router.websocket("/ws/approvals")
@signed_in_socket
async def approvals_inbox_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """The person's sidebar number and inbox stamp (see the module's docstring)."""
    async with AsyncExitStack() as stack:
        pubsub = await _connected(stack)
        code = await _serve(_Socket(websocket, signed, pubsub, asyncio.Queue(QUEUE_LIMIT)))
        if code is not None:
            await _close(websocket, code)
