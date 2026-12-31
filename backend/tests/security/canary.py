"""The canary suite's canaries and its places to look (PRD §10.5, §16.1).

A canary is a fresh random value planted as a credential. After the features ran, assert_nowhere searches every place
to look for every form of every canary (forms() of test_secret_leak.py) and fails on the first one it finds. A canary
may be only where the design allows it: the executor's memory, the vault door's answer to an allowed caller, the
handshake to guacd, the outgoing message to the mail server, the webhook or Telegram, the enrolment answer that
shows a new authenticator secret once (Seen.allowed), the Authorization header of a request to an agent's model,
which carries the provider key, and the Authorization (or API key) header of the model relay's request to a provider,
which carries it in place of the relay token. None of those is a place to look; the bodies of those requests, the
prompts, are, and so are the relay's answers to a sandbox, through a watched client (api_answers). Every document of
every search index is a place to look too, those of an index being built included."""

import asyncio
import base64
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from auth_helpers import audit_rows
from conftest import owner_session
from httpx import AsyncClient, Request, Response
from security.test_secret_leak import assert_no_form
from sqlalchemy import text

from app.core.config import get_settings
from app.core.valkey import valkey_client
from app.search.client import Meili

_REQUEST_ID = "canary_request_id"
_DRAIN = "canary-drain:"


@dataclass(frozen=True)
class Canary:
    kind: str
    value: bytes


def fresh(kind: str) -> Canary:
    return Canary(kind, b"mita44-" + kind.encode() + b"-" + os.urandom(8).hex().encode())


def ssh_canaries(openssh: bytes) -> list[Canary]:
    """The canaries of a private key in OpenSSH form: its base64 body with the whitespace removed, and the bytes it
    decodes to as hex."""
    body = "".join(line.strip() for line in openssh.decode().splitlines() if not line.startswith("-----"))
    return [Canary("ssh-key", body.encode()), Canary("ssh-key-hex", base64.b64decode(body).hex().encode())]


def _latin1(value: bytes) -> str:
    # Every byte stays one character, so an ASCII canary is found in any body, text or binary.
    return value.decode("latin-1")


@dataclass
class Seen:
    """What the features answered, logged and published while the suite ran.

    answers: (request id, where, text) of every answer of a watched client, its headers and its body.
    door_refusals: (where, text) of every answer of the vault door to a caller it refused.
    messages: (channel, data) of every Valkey message, from a PSUBSCRIBE * listener started before the features.
    allowed: the request IDs of the answers that may show a canary by design (the enrolment answer).
    models: the model stubs whose received requests are read as prompts (model_stub.ModelStub.requests).
    socket_messages: every message a watched session socket sent, as it arrived."""

    caplog: pytest.LogCaptureFixture
    answers: list[tuple[str, str, str]] = field(default_factory=list)
    door_refusals: list[tuple[str, str]] = field(default_factory=list)
    messages: list[tuple[str, str]] = field(default_factory=list)
    allowed: set[str] = field(default_factory=set)
    models: list = field(default_factory=list)
    socket_messages: list[str] = field(default_factory=list)
    _drained: asyncio.Event | None = None

    def watch(self, client: AsyncClient) -> None:
        """Records every answer the client gets from here on."""

        async def tag(request: Request) -> None:
            request.extensions[_REQUEST_ID] = uuid.uuid4().hex

        async def collect(response: Response) -> None:
            await response.aread()
            request = response.request
            headers = "\n".join(f"{name}: {value}" for name, value in response.headers.multi_items())
            where = f"{request.method} {request.url.path} {response.status_code}"
            self.answers.append((request.extensions[_REQUEST_ID], where, headers + "\n\n" + _latin1(response.content)))

        client.event_hooks["request"].append(tag)
        client.event_hooks["response"].append(collect)

    def hear(self, stub) -> None:
        """Reads the body of every request the model stub receives as a prompt, a place to look."""
        self.models.append(stub)

    def allow(self, response: Response) -> None:
        """Exempts one answer of a watched client: it shows a value by design."""
        self.allowed.add(response.request.extensions[_REQUEST_ID])

    @asynccontextmanager
    async def listening(self) -> AsyncIterator["Seen"]:
        """Collects every Valkey message published while the block runs."""
        client = valkey_client()
        pubsub = client.pubsub()
        await pubsub.psubscribe("*")

        async def listen() -> None:
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message is None:
                    continue
                channel = _latin1(message["channel"])
                if channel.startswith(_DRAIN):
                    if self._drained is not None:
                        self._drained.set()
                    continue
                self.messages.append((channel, _latin1(message["data"])))

        task = asyncio.create_task(listen())
        try:
            yield self
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await pubsub.aclose()
            await client.aclose()

    async def drain(self) -> None:
        """Waits until the listener has every message published before this call: Valkey delivers them in order."""
        self._drained = asyncio.Event()
        client = valkey_client()
        try:
            await client.publish(_DRAIN + uuid.uuid4().hex, b"")
        finally:
            await client.aclose()
        await asyncio.wait_for(self._drained.wait(), timeout=10)


Place = Callable[[Seen], Awaitable[list[tuple[str, str]]]]


async def tables(seen: Seen) -> list[tuple[str, str]]:
    """Every row of every public table, all its columns, read as the owner."""
    found = []
    async with owner_session() as session:
        names = await session.scalars(
            text(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = 'public' AND table_name NOT LIKE '\\_timescaledb%' ORDER BY table_name"
            )
        )
        for name in list(names):
            rows = await session.scalars(text(f'SELECT t::text FROM "{name}" t'))
            found += [(name, row) for row in rows]
    return found


async def audit_events(seen: Seen) -> list[tuple[str, str]]:
    return [("audit_log", row) for row in await audit_rows()]


async def log_records(seen: Seen) -> list[tuple[str, str]]:
    found = []
    for record in seen.caplog.records:
        found += [(record.name, record.getMessage()), (record.name, repr(record.args))]
    return found


async def api_answers(seen: Seen) -> list[tuple[str, str]]:
    return [(where, body) for request_id, where, body in seen.answers if request_id not in seen.allowed]


async def door_refusals(seen: Seen) -> list[tuple[str, str]]:
    return list(seen.door_refusals)


async def prompts(seen: Seen) -> list[tuple[str, str]]:
    """The body of every request an agent's model received: its messages and tools. Not its Authorization header."""
    return [
        (f"model request {request['path']}", json.dumps(request["body"]))
        for stub in seen.models
        for request in stub.requests
    ]


async def transcripts(seen: Seen) -> list[tuple[str, str]]:
    """Every row of every agent session's transcript, its content and its tool call, read as the owner."""
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT session_id, seq, role, content::text, tool_call_id FROM agent_messages ORDER BY seq")
        )
        return [
            (f"agent_messages {session_id} #{seq} {role}", f"{content} {call}")
            for session_id, seq, role, content, call in rows
        ]


async def socket_messages(seen: Seen) -> list[tuple[str, str]]:
    return [("session socket", message) for message in seen.socket_messages]


async def search_vectors(seen: Seen) -> list[tuple[str, str]]:
    """The words of every knowledge base entry's search vector, in their order. The vector breaks a value at its
    punctuation, so no form of one is in the row's text: the words are joined again with each mark a canary has."""
    found = []
    async with owner_session() as session:
        for mark in ("-", "_"):
            rows = await session.execute(
                text(
                    "SELECT e.id, string_agg(word.lexeme, :mark ORDER BY place) FROM kb_entries e,"
                    " unnest(e.search) word, unnest(word.positions) place GROUP BY e.id"
                ),
                {"mark": mark},
            )
            found += [(f"kb_entries.search of {entry_id}", words) for entry_id, words in rows]
    return found


PAGE = 1000  # documents of an index read at a time


async def search_indexes(seen: Seen) -> list[tuple[str, str]]:
    """Every document of every index of Meilisearch, those being built too, read with the master key."""
    found = []
    meili = Meili(os.environ["TEST_MEILI_URL"], os.environ["TEST_MEILI_MASTER_KEY"])
    try:
        for index in (await meili._ask("GET", "/indexes", params={"limit": 1000}))["results"]:
            name, offset, total = index["uid"], 0, 1
            while offset < total:
                paging = {"offset": offset, "limit": PAGE}
                page = await meili._ask("GET", f"/indexes/{name}/documents", params=paging)
                found += [(f"{name} {document['id']}", json.dumps(document)) for document in page["results"]]
                offset, total = offset + PAGE, page["total"]
    finally:
        await meili.close()
    return found


async def _read_key(client, key: bytes) -> list[bytes]:
    kind = (await client.type(key)).decode()
    if kind == "string":
        return [await client.get(key) or b""]
    if kind == "list":
        return await client.lrange(key, 0, -1)
    if kind == "hash":
        return [part for pair in (await client.hgetall(key)).items() for part in pair]
    if kind == "set":
        return list(await client.smembers(key))
    if kind == "zset":
        return await client.zrange(key, 0, -1)
    if kind == "stream":
        return [part for _, entry in await client.xrange(key, "-", "+") for pair in entry.items() for part in pair]
    return []


async def valkey(seen: Seen) -> list[tuple[str, str]]:
    """Every key and its value, read by its type, and every message the listener received."""
    await seen.drain()
    found = []
    client = valkey_client()
    try:
        async for key in client.scan_iter(count=500):
            parts = [key, *await _read_key(client, key)]
            found.append((f"valkey key {_latin1(key)}", "\n".join(_latin1(part) for part in parts)))
    finally:
        await client.aclose()
    return found + [(f"valkey channel {channel}", data) for channel, data in seen.messages]


async def old_key_folder(seen: Seen) -> list[tuple[str, str]]:
    """The folder of SSH_KEY_FILE is empty or absent: the takeover left no key behind."""
    folder = Path(get_settings().ssh_key_file).parent
    left = sorted(path.name for path in folder.iterdir()) if folder.exists() else []
    assert left == [], f"the old key folder holds {left}"
    return []


PLACES: list[Place] = [
    tables, search_vectors, search_indexes, audit_events, log_records, api_answers, door_refusals, prompts, transcripts,
    socket_messages, valkey, old_key_folder,
]


async def assert_nowhere(canaries: list[Canary], seen: Seen, places: list[Place] = PLACES) -> None:
    """No form of any canary is in any place to look. A text is searched as it is, and with its whitespace and
    escaped line breaks removed, so a key's body wrapped over lines is found too."""
    for place in places:
        for where, found in await place(seen):
            flat = "".join(found.replace("\\n", "").split())
            for canary in canaries:
                what = f"a {canary.kind} canary in {place.__name__}: {where}"
                assert_no_form(canary.value, found, what)
                assert_no_form(canary.value, flat, what)
