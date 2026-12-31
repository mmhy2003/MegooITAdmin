"""WS /api/ws/agent-session: an open chat's rows, proposals and partial reply, for the session's person, the Owner and
Auditors.

Browser to backend, each message at most 1 kB:
    {"type":"watch","session_id","after"}: watch this agent session, from the rows after seq `after`. A watch replaces
        the one before it, of the same session or another.
Backend to browser:
    {"type":"session","session","rows","proposals","open"}: the answer to each accepted watch. session is the session
        without its rows and with its write-ups, rows are its rows after `after`, proposals its proposals' summaries,
        newest first (at most 200), and open the whole proposals of those that wait or are approved.
    {"type":"rows","rows","turn_in_progress","totals":{"input_tokens","output_tokens","cost_microusd"},"ended_at",
        "write_ups"}: the rows added since and every write-up, sent when there are new rows or when the turn, the
        totals, ended_at or a write-up changed.
    {"type":"proposal","proposal"}: a whole proposal, new or changed since it was last sent.
    {"type":"text","text"}: the next piece of the partial reply, as the worker publishes it. It is shown, never stored:
        the answer's row follows.
    {"type":"refused","reason":"not_found"}: the session does not exist or the person may not read it, at the watch or
        at a recheck. The watch ends; the socket stays open.
    {"type":"error","detail":"invalid_message"} for any other message. The socket stays open.
Close codes:
    4401 not signed in, at the handshake or at a recheck every 30 seconds; 1013 the browser reads too slowly (a queue
    of 1,000 messages is full); 1011 the database cannot be read. A foreign Origin is refused with 403.

The socket reads the session from the database: every BUSY_TICK seconds while a turn is in progress, every IDLE_TICK
seconds otherwise, and at once when the live channel (app.agents.live) says "changed". It passes the channel's text
on. A message lost on the channel costs a later look. When Valkey is not set or cannot be reached, the ticks alone
serve the socket.

Per socket: one Valkey subscription, to the watched session's channel, and a bounded queue, and tasks in one
TaskGroup: the reader (client messages), the pump (Valkey), the ticker (the reads), the sender (the queue to the
browser) and the recheck. When one ends the socket, the others are cancelled and the socket closes. Logs name outcomes
and error classes, never rows, text or proposals.
"""

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from valkey.asyncio import Valkey
from valkey.asyncio.client import PubSub
from valkey.exceptions import ValkeyError

from app.agents import live, sessions_service
from app.approvals import views
from app.auth.socket import NOT_SIGNED_IN_CLOSE, SocketSession, recheck, signed_in_socket
from app.core.db import SessionLocal
from app.core.valkey import valkey_client

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_MESSAGE_BYTES = 1024
QUEUE_LIMIT = 1000
PROPOSAL_LIMIT = 200
RECHECK_EVERY = 30.0
BUSY_TICK = 1.0
IDLE_TICK = 15.0
OPEN_TIMEOUT = 5.0
SLOW_CLOSE = 1013
DATABASE_CLOSE = 1011
INVALID = {"type": "error", "detail": "invalid_message"}
NOT_FOUND = {"type": "refused", "reason": "not_found"}
OPEN_STATES = ("waiting", "approved")


class WatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["watch"]
    session_id: UUID
    after: int = Field(ge=0)


class _Closed(Exception):
    """Ends the socket's tasks. A code is sent to the browser; None when the browser has gone."""

    def __init__(self, code: int | None = None) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class _Watched:
    """The watched session and what the browser was last sent of it."""

    session_id: UUID
    after: int  # the last seq sent
    # The person may read it: its first read passed. Until then no text is passed on.
    admitted: bool = False
    turn_in_progress: bool = False
    totals: dict | None = None
    ended_at: datetime | None = None
    write_ups: str = "[]"  # as JSON
    summaries: dict[UUID, str] = field(default_factory=dict)  # each proposal's summary, as JSON
    sent: dict[UUID, str] = field(default_factory=dict)  # each whole proposal last sent, as JSON


class _Channel:
    """The socket's Valkey subscription to the watched session's channel. The pump reads Valkey's confirmations and
    hands them over with confirmed(). Once Valkey fails, the socket goes on without it."""

    def __init__(self, pubsub: PubSub) -> None:
        self.pubsub = pubsub
        self.name: str | None = None
        self.listening = asyncio.Event()  # the pubsub has a connection: the pump may read it
        self.failed = False
        self._waiting: dict[str, asyncio.Future] = {}

    async def move(self, name: str) -> None:
        """Subscribes to `name` instead of the channel before, and returns once Valkey confirmed it. A failure or no
        confirmation in time is logged: the ticks still read."""
        if self.failed or name == self.name:
            return
        old, self.name = self.name, name
        confirmed = asyncio.get_running_loop().create_future()
        self._waiting[name] = confirmed
        try:
            if old is not None:
                await self.pubsub.unsubscribe(old)
            await self.pubsub.subscribe(name)
            self.listening.set()
            await asyncio.wait_for(confirmed, OPEN_TIMEOUT)
        except TimeoutError:
            logger.warning("An agent session socket's subscription was not confirmed; it reads on ticks")
        except (ValkeyError, OSError) as error:
            self.fail(error)
        finally:
            self._waiting.pop(name, None)

    async def leave(self) -> None:
        """Unsubscribes from the channel, for a watch that was refused."""
        if self.failed or self.name is None:
            return
        old, self.name = self.name, None
        try:
            await self.pubsub.unsubscribe(old)
        except (ValkeyError, OSError) as error:
            self.fail(error)

    def confirmed(self, name: str) -> None:
        waiting = self._waiting.get(name)
        if waiting is not None and not waiting.done():
            waiting.set_result(None)

    def fail(self, error: Exception) -> None:
        # The error's message can hold the URL: its class only.
        logger.warning("An agent session socket lost Valkey (%s); it reads on ticks", type(error).__name__)
        self.failed = True
        for waiting in self._waiting.values():
            if not waiting.done():
                waiting.set_result(None)


@dataclass
class _Socket:
    websocket: WebSocket
    signed: SocketSession
    channel: _Channel | None
    queue: asyncio.Queue
    watched: _Watched | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    # A watch, a tick and the recheck read and replace the watch in turn.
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


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


async def _read(socket: _Socket, first: bool = False) -> None:
    """Reads the watched session and enqueues what changed: the whole session when `first`. The caller holds the lock.
    A session the person may not read (any more) is refused, and the watch ends."""
    watched = socket.watched
    if watched is None:
        return
    access = socket.signed.access
    try:
        async with SessionLocal() as db:
            try:
                session = await sessions_service.read(db, access, watched.session_id, watched.after)
            except HTTPException as error:
                if error.status_code != 404:
                    raise
                socket.watched = None
                if socket.channel is not None:
                    await socket.channel.leave()
                socket.enqueue(NOT_FOUND)
                return
            page = await views.list_proposals(db, access, None, None, watched.session_id, PROPOSAL_LIMIT, None)
            summaries = {summary.id: summary for summary in page.items}
            changed = {}
            for proposal_id, summary in summaries.items():
                as_json = summary.model_dump_json()
                new = proposal_id not in watched.summaries or watched.summaries[proposal_id] != as_json
                if (summary.state in OPEN_STATES) or (new and not first):
                    proposal = await views.read_proposal(db, access, proposal_id)
                    if proposal is not None:
                        changed[proposal_id] = proposal
                watched.summaries[proposal_id] = as_json
    except (SQLAlchemyError, OSError) as error:
        logger.warning("Closed an agent session socket, the database failed (%s)", type(error).__name__)
        raise _Closed(DATABASE_CLOSE) from None

    rows = [row.model_dump(mode="json") for row in session.messages]
    totals = {
        "input_tokens": session.input_tokens,
        "output_tokens": session.output_tokens,
        "cost_microusd": session.cost_microusd,
    }
    shown = session.model_dump(mode="json", exclude={"messages"})
    write_ups = json.dumps(shown["write_ups"])
    if first:
        socket.enqueue(
            {
                "type": "session",
                "session": shown,
                "rows": rows,
                "proposals": [summary.model_dump(mode="json") for summary in summaries.values()],
                "open": [proposal.model_dump(mode="json") for proposal in changed.values()],
            }
        )
        for proposal_id, proposal in changed.items():
            watched.sent[proposal_id] = proposal.model_dump_json()
    else:
        state = (session.turn_in_progress, totals, session.ended_at, write_ups)
        if rows or state != (watched.turn_in_progress, watched.totals, watched.ended_at, watched.write_ups):
            socket.enqueue(
                {
                    "type": "rows",
                    "rows": rows,
                    "turn_in_progress": session.turn_in_progress,
                    "totals": totals,
                    "ended_at": shown["ended_at"],
                    "write_ups": shown["write_ups"],
                }
            )
        for proposal_id, proposal in changed.items():
            as_json = proposal.model_dump_json()
            if watched.sent.get(proposal_id) != as_json:
                socket.enqueue({"type": "proposal", "proposal": proposal.model_dump(mode="json")})
                watched.sent[proposal_id] = as_json
    watched.admitted = True
    if session.messages:
        watched.after = session.messages[-1].seq
    watched.turn_in_progress, watched.totals, watched.ended_at = session.turn_in_progress, totals, session.ended_at
    watched.write_ups = write_ups


async def _watch(socket: _Socket, asked: WatchIn) -> None:
    """Subscribes before the first read, so no text falls between them; the pump passes text on only once that read
    admitted the watch."""
    async with socket.lock:
        socket.watched = _Watched(session_id=asked.session_id, after=asked.after)
        if socket.channel is not None:
            await socket.channel.move(live.channel(asked.session_id))
        await _read(socket, first=True)
    # The ticker picks the tick of the session now watched.
    socket.wake.set()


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
            asked = WatchIn.model_validate_json(text)
        except ValidationError:
            socket.enqueue(INVALID)
            continue
        await _watch(socket, asked)


async def _pump(socket: _Socket, channel: _Channel) -> None:
    """Valkey to the socket: "changed" wakes the ticker, text is passed on. On a Valkey error the socket goes on with
    the ticks alone."""
    await channel.listening.wait()
    try:
        while True:
            message = await channel.pubsub.get_message(ignore_subscribe_messages=False, timeout=1.0)
            if message is None:
                continue
            name = _text(message["channel"])
            if message["type"] == "subscribe":
                channel.confirmed(name)
                continue
            if message["type"] != "message" or name != channel.name:
                continue
            decoded = live.decode(message["data"])
            if decoded is None:
                continue
            if decoded.type == "changed":
                socket.wake.set()
            elif socket.watched is not None and socket.watched.admitted:
                socket.enqueue({"type": "text", "text": decoded.text})
    except (ValkeyError, OSError) as error:
        channel.fail(error)


async def _ticker(socket: _Socket) -> None:
    while True:
        watched = socket.watched
        tick = BUSY_TICK if watched is not None and watched.turn_in_progress else IDLE_TICK
        try:
            await asyncio.wait_for(socket.wake.wait(), tick)
        except TimeoutError:
            pass
        socket.wake.clear()
        async with socket.lock:
            await _read(socket)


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
            if socket.channel is not None:
                group.create_task(_pump(socket, socket.channel))
    except* _Closed as closed:
        code = closed.exceptions[0].code
    return code


async def _connected(stack: AsyncExitStack) -> _Channel | None:
    """A pubsub on Valkey, closed with the stack, or None when Valkey is not set or cannot be reached."""
    try:
        client: Valkey = valkey_client()
    except RuntimeError as error:
        logger.warning("An agent session socket reads on ticks only, Valkey is not set (%s)", type(error).__name__)
        return None
    stack.push_async_callback(client.aclose)
    try:
        await asyncio.wait_for(client.ping(), OPEN_TIMEOUT)
    except (ValkeyError, OSError, TimeoutError) as error:
        logger.warning("An agent session socket reads on ticks only, Valkey cannot be reached (%s)",
                       type(error).__name__)
        return None
    pubsub = client.pubsub()
    stack.push_async_callback(pubsub.aclose)
    return _Channel(pubsub)


@router.websocket("/ws/agent-session")
@signed_in_socket
async def agent_session_socket(websocket: WebSocket, signed: SocketSession) -> None:
    """An agent session's rows, proposals and partial reply (see the module's docstring)."""
    async with AsyncExitStack() as stack:
        channel = await _connected(stack)
        code = await _serve(_Socket(websocket, signed, channel, asyncio.Queue(QUEUE_LIMIT)))
        if code is not None:
            await _close(websocket, code)
