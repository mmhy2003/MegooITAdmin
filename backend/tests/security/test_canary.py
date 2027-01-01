"""The canary suite (PRD §10.5, §16.1): a fresh canary of each kind is planted through the API, every column that
keeps one holds a sealed blob, and each place to look of canary.py finds a canary put there on purpose. Then every
feature that opens a credential runs once, every opening a caller may not ask is refused, and no form of any canary is
in any place to look; no value is left outside the vault, and nothing but the re-seal reads the old key. A command
sent to the decision model is in no log record, whether the model answers or not. A proposal that names the agent's
secret, approved through the API and run end to end, leaves its canary nowhere. An agent session started through the
API and answered by the worker, which lists the secrets and runs an approved command naming the agent's secret, leaves
neither that canary nor its profile's provider key in a prompt, a transcript or any other place; the key reaches the
model only in the Authorization header. Model requests sent through the model relay with a relay token reach the
provider with the provider key, and leave neither the key in an answer, a log or any other place, nor the token at the
provider or, once refused, in the audit log. An ACP turn, whose test agent holds the session token and the relay
token in its sandbox, leaves neither token nor the provider key in any place, and the key reaches the model only in
the Authorization header. A message holding a secret-like token is refused, evidence holding the
agent's secret in several forms is stored redacted, and the reply written through the session socket leaves neither
canary in any place, the socket's messages included. An agent that writes, searches and reads the knowledge base with
its secret and a token in the arguments, while the gateway's loop prepares the entry for the embedding model, leaves
neither of them, nor that model's key, in any place; the key reaches the model only in the Authorization header.
A secret that a person typed into a message and a command stays in the chat and the command's record: the session's
interaction summary holds neither it nor a part of it. A secret in a container's name is in no server's facts, one in
the evidence that a resolution worked is stored redacted, one in a command or a written file behind a resolution is in no
answer to a colleague who reads the entry, and the text of an entry an agent was given is in the
transcript's row alone, not in a log, an event or the chat's API. A stored value in a server's role, a proposal's
command, a session's first message and an audit reason is in no search index, and an Owner who searches for the words
around it gets its marker. The Owner's searches after every feature ran bring back no canary either."""

import ast
import asyncio
import base64
import io
import json
import logging
import os
import urllib.parse
import uuid
import zipfile
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from acp_helpers import acp_world, make_acp_profile
from agents_helpers import ASK, ASKED, LIST_SERVERS, add_row, make_session, pending, profile_body, roles_of
from alerts_helpers import make_alert, make_rule
from approvals_helpers import as_role, make_approval, make_tool_call
from auth_helpers import (
    PASSWORD,
    add_grant,
    audit_rows,
    code_for,
    events,
    make_group,
    make_server,
    make_user,
    other_client,
    sign_in,
    signed_in,
)
from canary import (
    PAGE,
    PLACES,
    Canary,
    Seen,
    api_answers,
    assert_nowhere,
    audit_events,
    fresh,
    log_records,
    search_indexes,
    search_vectors,
    ssh_canaries,
    tables,
)
from collector_helpers import FAST, eventually, metric_rows, parts, pinned_server, streaming
from conftest import owner_session
from decision_stub import DecisionStub
from desktop_helpers import desktop_server, open_desktop
from embedding_stub import EmbeddingStub
from executor_helpers import approved_body, bearer, stored_secret
from executor_helpers import server as executor_server
from gateway_helpers import (
    TEST_KEY,
    call,
    fake_server_in,
    gateway_with_executor,
    make_inventory,
    make_person,
    mcp_client,
    running,
)
from gateway.test_resolution_worked import changed, writing_up
from httpx import AsyncClient
from indexer_helpers import drained, forget_outbox, live_indexes, outbox
from kb.test_facts import runs
from kb_helpers import agent_author, draft, link_commands, monitored, ran, save_as
from kb_tools_helpers import KbWorld, kb_world  # noqa: F401  (kb_world is a fixture)
from logs_helpers import log_file
from model_stub import ModelStub
from relay_helpers import KEY as RELAY_KEY
from relay_helpers import relay_app
from remote_helpers import next_text, open_terminal, terminal_server
from sinks import HttpSink, SmtpSink
from socket_helpers import connect, serving
from sqlalchemy import delete, func, text, update
from vault_door_helpers import (
    AGENT_TOKEN,
    BACKEND_TOKEN,
    COLLECTOR_TOKEN,
    GATEWAY_TOKEN,
    INDEXER_TOKEN,
    LOGS_TOKEN,
    caller_door,
    open_column,
    refusing_door,
    vault_app,
    vault_client,
)
from websockets.exceptions import ConnectionClosed

from app.agents import actions as agent_actions
from app.agents import gateway_client
from app.agents.live import Live
from app.agents.worker.runner import Runner
from app.alerts.models import Alert
from app.audit import Actor, Event
from app.audit.writer import record_alone
from app.audit import RiskClass
from app.auth.sessions import COOKIE
from app.collector.stream import Stream, Target
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.valkey import valkey_client
from app.decision.client import TEST_TIMEOUT_SECONDS
from app.executor import files
from app.gateway import tokens as gateway_tokens
from app.gateway.classifier import classify
from app.gateway.decision import DecisionModels, LiteLlmModel
from app.gateway.passage_loop import PassageLoop
from app.indexer.outbox import Outbox
from app.kb import facts, summaries
from app.kb import service as kb_service
from app.kb.models import KbEntry
from app.logs.sources import SOURCES, source_key
from app.logs.worker.links import Links
from app.logs.worker.source import Limits, RunningSource
from app.main import create_app
from app.notify import transports
from app.notify.sender import Sender
from app.relay import tokens as relay_tokens
from app.relay.audit import ACCESS_DENIED as RELAY_ACCESS_DENIED
from app.search.client import Meili
from app.search.indexes import INDEXES, next_name
from app.ssh import keys as ssh_keys
from app.vault.crypto import is_sealed_blob
from app.vault.door import use_door
from app.vault.value import SecretValue

pytestmark = pytest.mark.usefixtures("clean_alerts", "clean_decision_model", "clean_embedding_model")

PLACE = {place.__name__: place for place in PLACES}
DECISION_MODEL = "typesafe/jev-1.13"
EMBEDDING_MODEL = "openai/embed-stub"
AGENT_MODEL = "openai/megoo-stub"
SESSION_SOCKET = "/api/ws/agent-session"
REPORT_READY = {"tool_calls": [{"name": "report_ready", "arguments": {}}]}


@dataclass(frozen=True)
class Stored:
    """Where one planted value is kept: the table, the column and the row."""

    table: str
    column: str
    row_id: object


@pytest.fixture
async def seen(api, caplog, meili_master):
    """What the features answered, logged and published from here on, at DEBUG. Meilisearch is empty, and so is the
    outbox, which earlier tests filled."""
    await forget_outbox()
    caplog.set_level(logging.DEBUG)
    found = Seen(caplog)
    found.watch(api)
    async with found.listening():
        yield found


async def plant_all(
    api,
    clock,
    seen: Seen,
    fake_server,
    fake_desktop,
    *,
    hook_base: str = "https://hooks.example.com",
    mail: tuple[str, int, str] = ("mail.example.com", 587, "starttls"),
    decision_base: str = "https://models.example.com",
    embedding_base: str = "https://models.example.com",
    agent_base: str = "https://models.example.com",
) -> tuple[list[Canary], dict[str, Stored]]:
    """Plants through the API a canary desktop password, webhook URL path (at hook_base), Telegram bot token, email
    password (for the mail server at mail: host, port, security), model key (for the decision model at
    decision_base, switched on), embedding key (for the embedding model at embedding_base, switched on) and provider
    key (of an agent profile at agent_base), enrols a second person's authenticator and opens a terminal for a
    recording key. Returns the canaries and where each kind is kept."""
    desktop = fresh("desktop")
    webhook = fresh("webhook")
    telegram = Canary("telegram", b"987654:" + fresh("telegram").value)
    email = fresh("email")
    model_key = fresh("model-key")
    stored: dict[str, Stored] = {}

    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        seen.watch(browser)
        group = await make_group("canaries")
        server, _ = await desktop_server(browser, fake_desktop, group.id, "rdp")
        account = {"username": "canary", "password": desktop.value.decode()}
        added = await browser.post(f"/api/servers/{server.id}/desktop-accounts", json=account)
        assert added.status_code == 201, added.text
        stored["desktop"] = Stored("server_desktop_accounts", "password", uuid.UUID(added.json()["id"]))

        for canary, body in (
            (webhook, {"name": "Hook", "kind": "webhook_json", "url": f"{hook_base}/{webhook.value.decode()}"}),
            (telegram, {"name": "Chat", "kind": "telegram", "bot_token": telegram.value.decode(), "chat_id": "-100"}),
        ):
            created = await browser.post("/api/notification-channels", json=body)
            assert created.status_code == 200, created.text
            stored[canary.kind] = Stored("notification_channels", "secret", uuid.UUID(created.json()["id"]))

        host, port, security = mail
        settings = {"enabled": True, "host": host, "port": port, "security": security,
                    "username": "alerts", "password": email.value.decode(), "from_address": "alerts@example.com"}
        saved = await browser.put("/api/notifications/email", json=settings)
        assert saved.status_code == 200, saved.text
        stored["email"] = Stored("notification_email", "password", 1)

        decision = {"enabled": True, "model": DECISION_MODEL, "api_base": decision_base,
                    "api_key": model_key.value.decode()}
        saved = await browser.put("/api/decision-model", json=decision)
        assert saved.status_code == 200, saved.text
        stored["model-key"] = Stored("decision_model", "api_key", 1)

        embedding_key, stored["embedding-key"] = await plant_embedding_key(browser, embedding_base)

        provider_key, stored["agent-key"] = await plant_provider_key(browser, agent_base)

        shell = await terminal_server(browser, fake_server, group.id)
        async with serving(create_app()) as base:
            async with connect(base, "/api/ws/terminal", browser.cookies.get(COOKIE)) as ws:
                assert await open_terminal(ws, shell.id) == {"type": "accepted"}
                assert (await next_text(ws, timeout=30))["type"] == "opened"
        async with owner_session() as session:
            session_id = await session.scalar(
                text("SELECT id FROM remote_sessions WHERE server_id = :s"), {"s": shell.id}
            )
        stored["recording"] = Stored("remote_sessions", "recording_key", session_id)

    ada, _ = await make_user(email="ada@example.com", name="Ada", enrolled=False, platform_role=None)
    async with other_client(api) as person:
        seen.watch(person)
        signed = await person.post("/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD})
        assert signed.json() == {"status": "enrolment_required"}
        started = await person.post("/api/auth/mfa/enrol", json={})
        assert started.status_code == 200, started.text
        seen.allow(started)
        secret = started.json()["secret"]
        confirmed = await person.post("/api/auth/mfa/enrol/confirm", json={"code": code_for(secret, clock.now)})
        assert confirmed.status_code == 200, confirmed.text
    stored["totp"] = Stored("users", "totp_secret", ada.id)

    canaries = [desktop, webhook, telegram, email, model_key, embedding_key, provider_key]
    return [*canaries, Canary("totp", secret.encode())], stored


async def plant_embedding_key(browser, api_base: str) -> tuple[Canary, Stored]:
    """Switches on through the API, as the Owner's browser, the embedding model at api_base, whose key is a canary.
    Returns the canary and where it is kept."""
    embedding_key = fresh("embedding-key")
    settings = {"enabled": True, "model": EMBEDDING_MODEL, "api_base": api_base,
                "api_key": embedding_key.value.decode()}
    saved = await browser.put("/api/embedding-model", json=settings)
    assert saved.status_code == 200, saved.text
    return embedding_key, Stored("embedding_model", "api_key", 1)


async def plant_provider_key(browser, api_base: str) -> tuple[Canary, Stored]:
    """Creates through the API, as the Owner's browser, an agent profile of the model at api_base whose provider key
    is a canary. Returns the canary and where it is kept."""
    provider_key = fresh("agent-key")
    body = profile_body(name="Canary agent", model=AGENT_MODEL, api_base=api_base, api_key=provider_key.value.decode())
    created = await browser.post("/api/agent-profiles", json=body)
    assert created.status_code == 201, created.text
    return provider_key, Stored("agent_profiles", "api_key", uuid.UUID(created.json()["id"]))


async def test_every_kind_is_stored_as_a_sealed_blob(api, clock, seen, fake_server, fake_desktop):
    _, stored = await plant_all(api, clock, seen, fake_server, fake_desktop)

    assert set(stored) == {
        "desktop", "webhook", "telegram", "email", "model-key", "embedding-key", "agent-key", "recording", "totp",
    }
    async with owner_session() as session:
        for kind, where in stored.items():
            blob = await session.scalar(
                text(f"SELECT {where.column} FROM {where.table} WHERE id = :id"), {"id": where.row_id}
            )
            assert is_sealed_blob(blob), kind


@dataclass(frozen=True)
class Bench:
    """What a planted leak needs: the app's client, the clock, what was seen, the test's request for clean-ups and
    Meilisearch with the master key."""

    api: object
    clock: object
    seen: Seen
    request: pytest.FixtureRequest
    master: Meili


async def _in_a_log_record(canary: Canary, bench: Bench) -> None:
    logging.getLogger("app.canary").debug("planted %s", canary.value.decode())


async def _in_an_audit_row(canary: Canary, bench: Bench) -> None:
    await record_alone(Event(action="server.created", actor=Actor.system("canary"), reason=canary.value.decode()))


async def _in_a_table_row(canary: Canary, bench: Bench) -> None:
    await make_group(canary.value.decode())


async def _in_an_answer(canary: Canary, bench: Bench) -> None:
    async with signed_in(bench.api, bench.clock, "owner@example.com", "owner") as (_, browser):
        bench.seen.watch(browser)
        created = await browser.post("/api/server-groups", json={"name": canary.value.decode()})
    assert created.status_code == 200, created.text


async def _in_a_valkey_message(canary: Canary, bench: Bench) -> None:
    client = valkey_client()
    try:
        await client.publish(f"canary:{uuid.uuid4().hex}", canary.value)
    finally:
        await client.aclose()


def _in_a_valkey_key(kind: str):
    async def put(canary: Canary, bench: Bench) -> None:
        key = f"canary:{uuid.uuid4().hex}"
        client = valkey_client()
        try:
            if kind == "string":
                await client.set(key, canary.value)
            elif kind == "list":
                await client.rpush(key, b"other", canary.value)
            elif kind == "hash":
                await client.hset(key, mapping={"field": canary.value})
            elif kind == "set":
                await client.sadd(key, canary.value)
            elif kind == "zset":
                await client.zadd(key, {canary.value: 1})
            else:
                await client.xadd(key, {"field": canary.value})
            await client.expire(key, 60)
        finally:
            await client.aclose()

    put.__name__ = f"_in_a_valkey_{kind}"
    return put


async def _in_a_prompt(canary: Canary, bench: Bench) -> None:
    async with ModelStub() as stub, AsyncClient() as http:
        bench.seen.hear(stub)
        messages = [{"role": "user", "content": canary.value.decode()}]
        await http.post(f"{stub.url}/v1/chat/completions", json={"model": AGENT_MODEL, "messages": messages})


async def _in_a_transcript(canary: Canary, bench: Bench) -> None:
    person = await make_person(f"{uuid.uuid4().hex[:8]}@example.com")
    await make_session(person, None, ("user", {"text": canary.value.decode()}))


async def _in_a_socket_message(canary: Canary, bench: Bench) -> None:
    async with signed_in(bench.api, bench.clock, "leaker@example.com") as (person, browser):
        session_id = await make_session(person.id, None, ("user", {"text": canary.value.decode()}))
        async with serving(create_app()) as base, connect(base, SESSION_SOCKET, browser.cookies.get(COOKIE)) as ws:
            await ws.send(json.dumps({"type": "watch", "session_id": str(session_id), "after": 0}))
            bench.seen.socket_messages.append(await asyncio.wait_for(ws.recv(), 5))


async def _in_a_search_vector(canary: Canary, bench: Bench) -> None:
    async with owner_session() as session:
        words = func.to_tsvector("simple", canary.value.decode().replace("-", " "))
        session.add(KbEntry(type="runbook", title="Disk full", current_version=1, state="verified", search=words))
        await session.commit()


async def _in_a_search_index(canary: Canary, bench: Bench) -> None:
    # The last document of an index being built, past the first page.
    documents = [{"id": str(n), "title": "Disk full"} for n in range(PAGE)]
    documents.append({"id": str(PAGE), "commands": ["uptime", canary.value.decode()]})
    await bench.master.wait(await bench.master.write(next_name("approvals"), documents))


async def _in_the_old_key_folder(canary: Canary, bench: Bench) -> None:
    leftover = Path(get_settings().ssh_key_file).parent / "id_ed25519.leftover"
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_bytes(b"left behind")
    bench.request.addfinalizer(leftover.unlink)


LEAKS = [
    (_in_a_log_record, "log_records"),
    (_in_an_audit_row, "audit_events"),
    (_in_a_table_row, "tables"),
    (_in_an_answer, "api_answers"),
    (_in_a_valkey_message, "valkey"),
    *[(_in_a_valkey_key(kind), "valkey") for kind in ("string", "list", "hash", "set", "zset", "stream")],
    (_in_a_prompt, "prompts"),
    (_in_a_transcript, "transcripts"),
    (_in_a_socket_message, "socket_messages"),
    (_in_a_search_vector, "search_vectors"),
    (_in_a_search_index, "search_indexes"),
    (_in_the_old_key_folder, "old_key_folder"),
]


@pytest.mark.parametrize(("leak", "place"), LEAKS, ids=[leak.__name__.removeprefix("_") for leak, _ in LEAKS])
async def test_the_places_find_a_planted_leak(api, clock, seen, request, meili_master, leak, place):
    canary = fresh("leak")
    await assert_nowhere([canary], seen)

    await leak(canary, Bench(api, clock, seen, request, meili_master))

    with pytest.raises(AssertionError):
        await assert_nowhere([canary], seen, places=[PLACE[place]])
    with pytest.raises(AssertionError):
        await assert_nowhere([canary], seen)


async def test_a_door_refusal_holding_a_canary_is_found(api, seen):
    canary = fresh("refusal")
    seen.door_refusals.append(("collector opens a desktop password", f'{{"detail": "{canary.value.decode()}"}}'))

    with pytest.raises(AssertionError):
        await assert_nowhere([canary], seen, places=[PLACE["door_refusals"]])


async def test_an_allowed_answer_is_not_searched(api, clock, seen):
    canary = fresh("allowed")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, browser):
        seen.watch(browser)
        created = await browser.post("/api/server-groups", json={"name": canary.value.decode()})
    seen.allow(created)

    await assert_nowhere([canary], seen, places=[PLACE["api_answers"]])


async def test_the_platform_key_is_found_as_its_pem_lines_and_as_hex(api, seen, platform_ssh_key):
    canaries = ssh_canaries(platform_ssh_key.openssh)
    body = canaries[0].value
    logging.getLogger("app.canary").debug("key %s", platform_ssh_key.openssh.decode())

    assert [c.kind for c in canaries] == ["ssh-key", "ssh-key-hex"]
    assert b"\n" not in body and body in platform_ssh_key.openssh.replace(b"\n", b"")
    with pytest.raises(AssertionError):
        await assert_nowhere(canaries[:1], seen, places=[PLACE["log_records"]])
    logging.getLogger("app.canary").debug("hex %s", canaries[1].value.decode())
    with pytest.raises(AssertionError):
        await assert_nowhere(canaries[1:], seen, places=[PLACE["log_records"]])


@pytest.fixture
async def sinks(monkeypatch):
    """The outside world of notifications, local: an HTTP sink for webhooks and Telegram, an SMTP sink for mail, and
    plain HTTP allowed for webhooks. Returns (http sink, smtp sink, settings)."""
    settings = get_settings().model_copy(update={"webhook_allow_http": True})
    monkeypatch.setattr("app.notify.service.get_settings", lambda: settings)
    async with SmtpSink() as smtp, HttpSink(mail=smtp) as http:
        monkeypatch.setattr(transports, "TELEGRAM_API", http.url)
        yield http, smtp, settings


@pytest.fixture
async def decision_stub():
    """A local decision model's provider, answering every question as a read."""
    async with DecisionStub() as stub:
        yield stub


@pytest.fixture
async def embedding_stub():
    """A local embedding model's provider."""
    async with EmbeddingStub() as stub:
        yield stub


async def _owner_scalar(sql: str, **params):
    async with owner_session() as session:
        return await session.scalar(text(sql), params)


def _door_texts(answer) -> str:
    headers = "\n".join(f"{name}: {value}" for name, value in answer.headers.multi_items())
    return headers + "\n\n" + answer.text


@contextmanager
def asking_as(app, token: str):
    """No key held, and door() pointed at the vault door with this caller's token, so the next sign-in asks for it."""
    ssh_keys.forget()
    use_door(caller_door(app, token))
    try:
        yield
    finally:
        ssh_keys.forget()
        use_door(caller_door(app, BACKEND_TOKEN))


async def index_all(app, master: Meili, indexer_sessions) -> None:
    """Makes the live indexes and works the outbox off as the indexer does: with its database role, its key of
    Meilisearch and its token at the vault door."""
    async with live_indexes(master) as meili:
        with asking_as(app, INDEXER_TOKEN):
            await drained(Outbox(indexer_sessions, meili))
    assert await outbox() == []


async def found_texts(browser, seen: Seen, word: str, **params) -> list[str]:
    """The title and the excerpt of each result of a search, each in one piece. A match splits them in the answer, and
    could split a canary too, so the whole texts are kept with the answers to look in."""
    answer = await browser.get("/api/search", params={"q": word, **params})
    assert answer.status_code == 200, answer.text
    texts = []
    for result in answer.json()["items"]:
        for pieces in (result["title"], (result["excerpt"] or {"pieces": []})["pieces"]):
            texts.append("".join(piece["text"] for piece in pieces))
    seen.answers.append(("search", f"the texts found with {word}", "\n".join(texts)))
    return texts


async def test_no_canary_leaks_through_any_feature(
    api, clock, seen, vault_door, executor_door, executor_sessions, fake_server, fake_desktop, platform_ssh_key,
    no_held_key, collector_sessions, logs_sessions, gateway_sessions, indexer_sessions, meili_master, sinks,
    decision_stub, embedding_stub,
):
    http, smtp, settings = sinks
    seen.hear(embedding_stub)
    app = vault_app(executor_sessions)
    use_door(caller_door(app, BACKEND_TOKEN))
    seen.watch(executor_door)

    # 1. Every canary planted; the backend asks the vault door for the platform key at the terminal's sign-in.
    canaries, stored = await plant_all(
        api, clock, seen, fake_server, fake_desktop,
        hook_base=f"{http.url}/hooks", mail=("127.0.0.1", smtp.port, "none"), decision_base=decision_stub.url,
        embedding_base=embedding_stub.url,
    )
    session_id = stored["recording"].row_id
    recording_key = open_column(
        "recording-key", session_id,
        await _owner_scalar("SELECT recording_key FROM remote_sessions WHERE id = :id", id=session_id),
    )
    canaries += [Canary("recording-key", recording_key.hex().encode()),
                 Canary("recording-key-b64", base64.b64encode(recording_key))]
    canaries += ssh_canaries(platform_ssh_key.openssh)
    target = await executor_server(fake_server, "canary-exec")
    agent = fresh("agent")
    await stored_secret("CANARY_SECRET", agent.value, server_id=target.id)
    canaries.append(agent)

    # 2. A sign-in with a code, checked by the executor, by a person whose secret is a canary too.
    keeper, keeper_secret = await make_user(email="keeper@example.com", name="Keeper", platform_role="owner")
    canaries.append(Canary("totp-keeper", keeper_secret.encode()))
    async with other_client(api) as browser:
        seen.watch(browser)
        await sign_in(browser, clock, keeper_secret, email="keeper@example.com")

        # 3. A desktop on the fake desktop, with the canary password: guacd gets it, the desktop refuses it.
        account_id = stored["desktop"].row_id
        server_id = await _owner_scalar("SELECT server_id FROM server_desktop_accounts WHERE id = :id", id=account_id)
        async with serving(create_app()) as base:
            async with connect(base, "/api/ws/desktop", browser.cookies.get(COOKIE)) as ws:
                assert await open_desktop(ws, server_id, account_id) == {"type": "accepted"}
                assert await next_text(ws, timeout=40) == {"type": "failed", "detail": "sign_in_refused"}

        # 4. A channel test, and one delivery to every channel and the mail.
        tested = await browser.post(f"/api/notification-channels/{stored['webhook'].row_id}/test")
        assert tested.status_code == 200 and tested.json()["ok"], tested.text
        alerting = await make_server((await make_group("alerting")).id, "db-prod-01")
        await make_alert(alerting.id, fired_at=datetime.now(UTC), rule=await make_rule())
        sender = Sender(SessionLocal, settings=settings)
        await sender.dispatch()
        assert await sender.send_due() == 3

        # 5. The terminal's recording, replayed once its session has ended.
        await eventually(lambda: _owner_scalar(
            "SELECT ended_at IS NOT NULL FROM remote_sessions WHERE id = :id", id=session_id
        ))
        replayed = await browser.get(f"/api/remote-sessions/{session_id}/recording")
        assert replayed.status_code == 200, replayed.text

        # 6. A connection test of the terminal's server.
        shell_id = await _owner_scalar("SELECT server_id FROM remote_sessions WHERE id = :id", id=session_id)
        connected = await browser.post(f"/api/servers/{shell_id}/connection-test")
        assert connected.status_code == 200 and connected.json()["ok"], connected.text

        # 7. A test of the decision model and one of the embedding model: the backend opens each key and sends it to
        # its model. And an entry for the gateway to prepare.
        model_tested = await browser.post("/api/decision-model/test")
        assert model_tested.status_code == 200 and model_tested.json()["ok"], model_tested.text
        embedding_tested = await browser.post("/api/embedding-model/test")
        assert embedding_tested.status_code == 200 and embedding_tested.json()["ok"], embedding_tested.text
        entry = {"group_id": None, "type": "runbook", "title": "Disk full", "body": "Empty the disk."}
        written = await browser.post("/api/kb/entries", json=entry)
        assert written.status_code == 201, written.text

    # 8. One collector stream and one log source, each asking the vault door with its own token, and one command
    # classified by the gateway, which asks for the model key with its own, as its loop does for the embedding key.
    valkey = valkey_client()
    try:
        with asking_as(app, COLLECTOR_TOKEN):
            metered = await pinned_server(fake_server, "canary-metrics")
            publisher, writer, status = parts(collector_sessions, valkey)
            stream = Stream(Target.of(metered), publisher=publisher, writer=writer, status=status, timings=FAST)
            async with streaming(stream, writer):
                await eventually(lambda: metric_rows(metered.id))
        with asking_as(app, LOGS_TOKEN):
            logged = await pinned_server(fake_server, "canary-logs")
            path = log_file("canary")
            fake_server.append(path, "one line\n")
            source = SOURCES.validate_python({"server_id": str(logged.id), "kind": "file", "path": path})
            running = RunningSource(source_key(source), source, logged, links=Links(), valkey=valkey,
                                    limits=Limits(batch_every=0.05))
            running.start(lambda _: None)
            try:
                await eventually(lambda: running.snapshot()[1] == 1)
            finally:
                await running.stop()
        with asking_as(app, GATEWAY_TOKEN):
            model = await DecisionModels(gateway_sessions).model_now(timeout=TEST_TIMEOUT_SECONDS)
            classified = await classify("frobnicate --all", [], model)
            assert await PassageLoop(gateway_sessions).run_pass() == 1
        assert (classified.risk_class, classified.silent) == (RiskClass.SERVER_READ, None)
    finally:
        await valkey.aclose()
    keys_sent = [request["authorization"] for request in decision_stub.requests]
    model_key = next(canary for canary in canaries if canary.kind == "model-key")
    assert keys_sent == [f"Bearer {model_key.value.decode()}"] * 2
    embedding_keys_sent = [request["authorization"] for request in embedding_stub.requests]
    embedding_key = next(canary for canary in canaries if canary.kind == "embedding-key")
    assert embedding_keys_sent == [f"Bearer {embedding_key.value.decode()}"] * 2

    # 9. One execution with the agent secret, through the executor's door.
    ran = await executor_door.post(
        "/internal/executions",
        json=await approved_body(target.id, 'echo "$CANARY_SECRET"', ["CANARY_SECRET"]),
        headers=bearer(),
        timeout=60,
    )
    assert ran.status_code == 200 and ran.json()["output"] == "[REDACTED:CANARY_SECRET]\n", ran.text
    # The stored output is a place to look too: the tables place reads every row of executions.
    async with owner_session() as session:
        output = await session.scalar(
            text("SELECT output FROM executions WHERE id = :id"), {"id": ran.json()["execution_id"]}
        )
    assert output == "[REDACTED:CANARY_SECRET]\n"
    assert any(table == "executions" for table, _ in await PLACE["tables"](seen))

    # 10. Every opening the collector, the logs worker, the gateway, the agent worker and the indexer may
    # not ask, each refused.
    asks = {
        "ssh-key": None,
        "desktop-password": {"account_id": str(account_id)},
        "channel-secret": {"channel_id": str(stored["webhook"].row_id)},
        "email-password": None,
        "recording-key": {"session_id": str(session_id)},
        "totp-check": {"user_id": str(stored["totp"].row_id), "code": "123456", "pending": False, "last_step": None},
        "model-key": None,
        "embedding-key": None,
        "agent-key": {"agent_profile_id": str(stored["agent-key"].row_id)},
    }
    callers_allowed = (
        ("collector", COLLECTOR_TOKEN, {"ssh-key"}),
        ("logs", LOGS_TOKEN, {"ssh-key"}),
        ("gateway", GATEWAY_TOKEN, {"model-key", "embedding-key"}),
        ("agent", AGENT_TOKEN, {"agent-key"}),
        ("indexer", INDEXER_TOKEN, set()),
    )
    for caller, token, allowed in callers_allowed:
        async with vault_client(app, token) as client:
            for kind, body in asks.items():
                if kind in allowed:
                    continue
                refused = await client.post(f"/internal/openings/{kind}", json=body)
                assert (refused.status_code, refused.json()) == (403, {"detail": "not_allowed"}), (caller, kind)
                seen.door_refusals.append((f"{caller} opens {kind}", _door_texts(refused)))

    async with owner_session() as session:
        callers = set(await session.scalars(text("SELECT DISTINCT caller FROM vault_openings WHERE kind = 'ssh-key'")))
        model_key_callers = set(
            await session.scalars(text("SELECT DISTINCT caller FROM vault_openings WHERE kind = 'model-key'"))
        )
        embedding_key_callers = set(
            await session.scalars(text("SELECT DISTINCT caller FROM vault_openings WHERE kind = 'embedding-key'"))
        )
    assert callers == {"backend", "collector", "logs"}
    assert model_key_callers == {"backend", "gateway"}
    assert embedding_key_callers == {"backend", "gateway"}

    # 11. Everything above in the search indexes, each of which holds a document, and an Owner's searches. Never for a
    # canary's value: the test's own client logs the address it asks.
    await index_all(app, meili_master, indexer_sessions)
    counts = {name: await meili_master.count(name) for name in INDEXES}
    assert all(counts.values()), counts
    async with signed_in(api, clock, "searcher@example.com", "owner") as (_, browser):
        seen.watch(browser)
        found = [await found_texts(browser, seen, word, limit=50) for word in ("canary", "web", "disk", "server")]
    assert any(found), "no search found anything"

    # 12. No form of any canary anywhere it must not be.
    await assert_nowhere(canaries, seen)

    # 13. The webhook got its URL: an allowed place, and proof that the delivery ran.
    webhook = next(canary for canary in canaries if canary.kind == "webhook")
    assert any(webhook.value.decode() in post["path"] for post in http.received)


async def test_no_command_sent_to_the_decision_model_is_in_a_log_record(seen, decision_stub):
    canary = fresh("command")
    model = LiteLlmModel(DECISION_MODEL, decision_stub.url, SecretValue(b"k" * 20), timeout=TEST_TIMEOUT_SECONDS)

    decision_stub.status = 500
    silent = await classify("frobnicate " + canary.value.decode(), [], model)
    decision_stub.status = 200
    answered = await classify("frobnicate " + canary.value.decode(), [], model)

    assert (silent.risk_class, silent.silent) == (RiskClass.CHANGE, "provider_error")
    assert (answered.risk_class, answered.silent) == (RiskClass.SERVER_READ, None)
    assert [canary.value.decode() in request["body"]["state"] for request in decision_stub.requests] == [True, True]
    await assert_nowhere([canary], seen, places=[PLACE["log_records"]])



async def test_no_secret_like_reason_leaks_through_an_export(api, clock, seen):
    canary = Canary("github-token", b"ghp_" + os.urandom(18).hex().encode())
    token = canary.value.decode()

    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        seen.watch(client)
        response = await client.post("/api/audit/exports", params={"q": token}, json={"format": "csv", "reason": token})

    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        files = {name: package.read(name) for name in package.namelist()}
    assert canary.value not in files["manifest.json"]
    assert canary.value not in files["events.csv"]
    await assert_nowhere([canary], seen, [tables, audit_events, log_records])


async def test_no_canary_leaks_through_the_knowledge_base(api, clock, seen):
    canary = fresh("kb")
    value = canary.value.decode()
    group = await make_group("kb canary")
    await stored_secret("KB_CANARY", canary.value, group_id=group.id)
    body = f"We rotated {value} today.\n\n```evidence web-1\nkey={value}\n```\n"

    async with signed_in(api, clock, "admin@example.com") as (admin, client):
        seen.watch(client)
        await add_grant(admin.id, group.id, "admin")
        created = await client.post(
            "/api/kb/entries",
            json={
                "group_id": str(group.id), "type": "resolution", "title": f"Rotate {value}", "body": body,
                "tags": ["rotation"], "server_ids": [],
            },
        )
        assert created.status_code == 201, created.text
        entry = created.json()["id"]
        changed = await client.put(
            f"/api/kb/entries/{entry}", json={"title": f"Rotate {value} again", "body": body, "base_version": 1}
        )
        assert changed.status_code == 200, changed.text
        refused = await client.post(
            "/api/kb/entries",
            json={
                "group_id": str(group.id), "type": "runbook", "title": "Tokens",
                "body": f"{value} and ghp_{os.urandom(18).hex()}", "tags": [], "server_ids": [],
            },
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["reason"] == "secret_like"
        assert "[REDACTED:KB_CANARY]" in refused.json()["detail"]["body"]

    await save_as(await agent_author(admin), kb_service.change, uuid.UUID(entry), draft(body=f"Agent saw {value}."), 2)

    async with owner_session() as session:
        bodies = list(await session.scalars(text("SELECT body FROM kb_versions ORDER BY number")))
    assert bodies[0] == "We rotated [REDACTED:KB_CANARY] today.\n\n```evidence web-1\nkey=[REDACTED:KB_CANARY]\n```\n"
    assert bodies[-1] == "Agent saw [REDACTED:KB_CANARY]."
    await assert_nowhere([canary], seen, [tables, audit_events, log_records, api_answers])


async def test_no_canary_leaks_through_the_kb_tools(api, clock, seen, kb_world: KbWorld):
    staging, token = kb_world.inventory.staging, kb_world.inventory.operator_token
    agent = fresh("agent")
    value = agent.value.decode()
    await stored_secret("CANARY_SECRET", agent.value, server_id=staging.id, group_id=staging.server_group_id)
    github = Canary("github-token", b"ghp_" + os.urandom(18).hex().encode())
    seen.hear(kb_world.stub)
    use_door(kb_world.backend_door)
    async with signed_in(api, clock, "embedder@example.com", "owner") as (_, browser):
        seen.watch(browser)
        embedding_key, _ = await plant_embedding_key(browser, kb_world.stub.url)
    use_door(kb_world.gateway_door)

    async def asked(name: str, arguments: dict) -> tuple[bool, dict]:
        # As the agent worker calls a tool: with its own client, whose log is a place to look too.
        async with gateway_client.connect(kb_world.url, token) as gateway:
            called = await gateway.call(name, arguments)
        seen.answers.append((uuid.uuid4().hex, f"{name} answer", json.dumps(called.answer)))
        return called.is_error, called.answer

    # 1. An entry with the secret in its title and, in several forms, in its body, and a token beside it.
    body = (
        f"The disk filled up with {value}.\n\n```evidence web-1\nhex {agent.value.hex()}\n"
        f"base64 {base64.b64encode(agent.value).decode()}\n```\n\nToken {github.value.decode()}."
    )
    new = {"type": "resolution", "title": f"Disk full of {value}", "body": body, "servers": ["web-1"]}
    is_error, written = await asked("kb_write", new)
    assert not is_error, written
    assert (written["redacted"], written["masked"], written["markers"]) == (4, 1, ["CANARY_SECRET"])

    # 2. Writes refused with the secret in their arguments: by the schema, and by the service.
    assert await asked("kb_write", {"title": new["title"], "body": body}) == (True, {"error": "invalid_arguments"})
    assert await asked("kb_write", {**new, "tags": [value]}) == (True, {"error": "secret_in_tags"})

    # 3. A search with the token in its query, before the entry is ready; the entry read; and the loop's pass.
    is_error, by_words = await asked("kb_search", {"query": f"disk {github.value.decode()}"})
    assert not is_error, by_words
    assert [(found["id"], found["matched_by"]) for found in by_words["results"]] == [(written["id"], ["words"])]
    is_error, read = await asked("kb_read", {"entry_id": written["id"]})
    assert not is_error, read
    assert read["title"] == "Disk full of [REDACTED:CANARY_SECRET]"
    assert read["body"].count("[REDACTED:CANARY_SECRET]") == 3 and "Token [SECRET-LIKE]." in read["body"]
    assert await kb_world.fill() == 1

    # 4. A search that shares no word with the entry finds it by meaning.
    is_error, by_meaning = await asked("kb_search", {"query": "storage"})
    assert not is_error, by_meaning
    assert by_meaning["meaning_search"] == "on"
    assert [(found["id"], found["matched_by"]) for found in by_meaning["results"]] == [(written["id"], ["meaning"])]

    # The two queries and the entry's passages reached the model, with the key only in the Authorization header.
    sent = [request["body"]["input"] for request in kb_world.stub.requests]
    assert len(sent) == 3 and "[REDACTED:CANARY_SECRET]" in json.dumps(sent[1])
    bearer_key = f"Bearer {embedding_key.value.decode()}"
    assert [request["authorization"] for request in kb_world.stub.requests] == [bearer_key] * 3
    calls = await _owner_scalar("SELECT count(*) FROM tool_calls WHERE tool LIKE 'kb\\_%'")
    assert calls == 6
    await assert_nowhere([agent, embedding_key, github], seen)


async def _kb_rows(seen: Seen) -> list[tuple[str, str]]:
    """Every row of the knowledge base's tables."""
    return [(table, row) for table, row in await tables(seen) if table.startswith("kb_")]


async def _kb_events(seen: Seen) -> list[tuple[str, str]]:
    """Every event of the knowledge base's own actions."""
    return [("audit_log", row) for row in await audit_rows() if json.loads(row)["action"].startswith("kb_entry.")]


async def _summary_after(api, clock, seen: Seen, message: str, *, command: str) -> str:
    """The body of the interaction summary of a session started with the message and ended through the API, in which
    the command ran."""
    server = await make_server((await make_group("summaries")).id, "web-1")
    async with signed_in(api, clock, "asker@example.com", "owner") as (person, browser):
        seen.watch(browser)
        _, stored = await plant_provider_key(browser, "https://models.example.com")
        start = {"agent_profile_id": str(stored.row_id), "message": message}
        started = await browser.post("/api/agent-sessions", json=start)
        assert started.status_code == 200, started.text
        session_id = uuid.UUID(started.json()["id"])
        await ran(person, session_id, server, command)
        await add_row(session_id, "assistant", {"text": "Done.", "tool_calls": []})
        ended = await browser.post(f"/api/agent-sessions/{session_id}/end")
        assert ended.status_code == 200, ended.text
    # Past the wait for a write-up, which nobody runs here.
    await as_role(
        "UPDATE agent_sessions SET ended_at = now() - interval '31 minutes' WHERE id = :id", {"id": session_id}
    )

    assert await summaries.run_pass() == 1

    return await _owner_scalar(
        "SELECT v.body FROM kb_versions v JOIN kb_entries e ON e.id = v.entry_id WHERE e.agent_session_id = :id",
        id=session_id,
    )


async def test_a_canary_in_a_session_is_in_no_summary(api, clock, seen, vault_door):
    canary = fresh("typed")
    value = canary.value.decode()
    # A secret of another group than the one the session worked in: a summary is redacted against the whole vault.
    await stored_secret("TYPED_CANARY", canary.value, group_id=(await make_group("elsewhere")).id)

    body = await _summary_after(api, clock, seen, f"Log in with {value} please", command=f"mysql -p'{value}' -e 'x'")

    assert "- Log in with [REDACTED:TYPED_CANARY] please" in body
    assert "`mysql -p'[REDACTED:TYPED_CANARY]' -e 'x'`" in body
    # The chat and the command's record keep what the person typed: what is checked is what the platform made of it.
    await assert_nowhere([canary], seen, [_kb_rows, search_vectors, _kb_events, log_records])
    assert len(await _kb_events(seen)) == 1


@pytest.mark.parametrize(
    ("before", "between"),
    [("x" * 58 + " ", "-"), ("", "  ")],
    ids=["cut-by-the-title", "folded-by-the-title"],
)
async def test_no_part_of_a_canary_is_in_a_summarys_title(api, clock, seen, vault_door, before, between):
    """A session's title is the start of its first message, folded and cut: what is left of a secret there is one
    that no redaction knows."""
    first, second = os.urandom(6).hex(), os.urandom(6).hex()
    canary = Canary("typed", f"{first}{between}{second}".encode())
    await stored_secret("TYPED_CANARY", canary.value)

    body = await _summary_after(api, clock, seen, f"{before}{canary.value.decode()} is refused", command="uptime")

    assert "[REDACTED:TYPED_CANARY] is refused" in body
    halves = [Canary("first half", first.encode()), Canary("second half", second.encode())]
    await assert_nowhere(halves, seen, [_kb_rows, search_vectors, _kb_events])


async def test_a_canary_in_a_containers_name_is_in_no_facts(api, clock, seen, vault_door):
    canary = fresh("container")
    group = await make_group("facts")
    await stored_secret("NAME_CANARY", canary.value, group_id=group.id)
    server = await monitored(group.id, "web-1")
    await runs(server.id, f"job-{canary.value.decode()}")

    assert await facts.run_pass() == 1

    entry_id = await _owner_scalar("SELECT entry_id FROM kb_facts WHERE server_id = :id", id=server.id)
    async with signed_in(api, clock, "reader@example.com", "owner") as (_, browser):
        seen.watch(browser)
        read = await browser.get(f"/api/kb/entries/{entry_id}")
        assert read.status_code == 200, read.text
    assert "job-[REDACTED:NAME_CANARY] (nginx:1.27)" in read.text
    stored = await _owner_scalar("SELECT data::text || text FROM kb_facts WHERE entry_id = :id", id=entry_id)
    assert stored.count("job-[REDACTED:NAME_CANARY]") == 2
    assert len(await events("kb_entry.facts_changed")) == 1
    # The collector's own table keeps the name as Docker told it.
    await assert_nowhere([canary], seen, [_kb_rows, search_vectors, audit_events, log_records, api_answers])


async def test_a_canary_in_the_evidence_is_masked(api, clock, seen, kb_world: KbWorld):
    staging = kb_world.inventory.staging
    secret = fresh("evidence")
    github = Canary("github-token", b"ghp_" + os.urandom(18).hex().encode())
    await stored_secret("EVIDENCE_CANARY", secret.value, group_id=staging.server_group_id)
    session_id = await writing_up(kb_world)
    await changed(kb_world, session_id)
    token = gateway_tokens.make(TEST_KEY, session_id, "write_up")
    evidence = (
        f"Signed in with {secret.value.decode()} ({secret.value.hex()},"
        f" {base64.b64encode(secret.value).decode()}) and {github.value.decode()}."
    )

    async def asked(name: str, arguments: dict) -> tuple[bool, dict]:
        # As the agent worker calls a tool: with its own client, whose log is a place to look too.
        async with gateway_client.connect(kb_world.url, token) as gateway:
            called = await gateway.call(name, arguments)
        seen.answers.append((uuid.uuid4().hex, f"{name} answer", json.dumps(called.answer)))
        return called.is_error, called.answer

    new = {"type": "resolution", "title": "Login fails", "body": "Restart the login service.", "servers": ["web-1"]}
    is_error, written = await asked("kb_write", new)
    assert not is_error, written
    report = {"entry_id": written["id"], "evidence": evidence}
    # Refused by the schema, for a server that is no argument, then taken.
    assert await asked("resolution_worked", {**report, "server": "web-1"}) == (True, {"error": "invalid_arguments"})
    is_error, worked = await asked("resolution_worked", report)
    assert not is_error, worked

    stored = await _owner_scalar("SELECT evidence FROM kb_worked")
    marker = "[REDACTED:EVIDENCE_CANARY]"
    assert stored == f"Signed in with {marker} ({marker}, {marker}) and [SECRET-LIKE]."
    calls = "SELECT count(*) FROM tool_calls WHERE tool = 'resolution_worked' AND arguments ? 'evidence_length'"
    assert await _owner_scalar(calls) == 2
    assert len(await events("kb_entry.worked")) == 1
    use_door(kb_world.backend_door)
    async with signed_in(api, clock, "reader@example.com", "owner") as (_, browser):
        seen.watch(browser)
        read = await browser.get(f"/api/kb/entries/{written['id']}")
        assert read.status_code == 200 and marker in read.text, read.text
    await assert_nowhere([secret, github], seen)


async def test_a_canary_in_a_command_behind_a_resolution_reaches_no_colleague(api, clock, seen, vault_door):
    """An Operator who may read neither the proposal nor its event reads the resolution that links the commands."""
    canary, written = fresh("command"), Canary("written", os.urandom(12).hex().encode())
    github = Canary("github-token", b"ghp_" + os.urandom(18).hex().encode())
    group = await make_group("proof")
    await stored_secret("COMMAND_CANARY", canary.value, group_id=group.id)
    server = await make_server(group.id, "web-1")
    author, _ = await make_user(email="author@example.com", name="author", platform_role=None)
    await add_grant(author.id, group.id, "operator")
    agent = await agent_author(author)
    entry = (await save_as(agent, kb_service.create, group.id, "resolution", draft(server_ids=[server.id]))).entry
    content = files.canonical("/etc/app.conf", True, content=f"word {written.value.decode()}\n")
    typed = f"mysql -p'{canary.value.decode()}' -e '{github.value.decode()}'"
    ids = [
        (await ran(author, agent.session.id, server, typed))[0],
        (await ran(author, agent.session.id, server, content, kind="file_write"))[0],
    ]
    await link_commands(entry.id, *ids)

    async with signed_in(api, clock, "colleague@example.com") as (colleague, browser):
        await add_grant(colleague.id, group.id, "operator")
        seen.watch(browser)
        read = await browser.get(f"/api/kb/entries/{entry.id}")
        assert read.status_code == 200, read.text

    assert [(command["command"], command["audit_event"]) for command in read.json()["commands"]] == [
        ("mysql -p'[REDACTED:COMMAND_CANARY]' -e '[SECRET-LIKE]'", None),
        ("/etc/app.conf", None),
    ]
    # The commands' own records keep what ran: what is checked is what the knowledge base makes of them.
    places = [_kb_rows, search_vectors, _kb_events, log_records, api_answers]
    await assert_nowhere([canary, github, written], seen, places)


async def test_a_canary_in_a_given_entry_reaches_neither_the_log_nor_the_chats_api(
    api, clock, seen, kb_world: KbWorld, worker_sessions, executor_sessions
):
    """The word is no secret, so nothing redacts it: only the code keeps an entry's text where it belongs."""
    word = Canary("entry-text", b"zebra" + os.urandom(8).hex().encode())
    text_of_entry = f"ENOSPC: remove the old logs of {word.value.decode()}."
    entry = await kb_world.write_entry(None, type="resolution", title="Disk full", body=text_of_entry)
    settings = get_settings().model_copy(update={"gateway_url": kb_world.url, "gateway_session_key": TEST_KEY})

    use_door(kb_world.backend_door)
    async with ModelStub() as stub, signed_in(api, clock, "asker@example.com", "owner") as (_, browser):
        seen.watch(browser)
        _, stored = await plant_provider_key(browser, stub.url)
        started = await browser.post(
            "/api/agent-sessions", json={"agent_profile_id": str(stored.row_id), "message": "web-1 says ENOSPC"}
        )
        assert started.status_code == 200, started.text
        session_id = uuid.UUID(started.json()["id"])
        stub.script = [{"text": "I will remove the old logs."}]
        vault = caller_door(vault_app(executor_sessions), AGENT_TOKEN)
        async with serving(create_app()) as base, connect(base, SESSION_SOCKET, browser.cookies.get(COOKIE)) as ws:
            async with recording(ws, seen):
                await ws.send(json.dumps({"type": "watch", "session_id": str(session_id), "after": 0}))
                use_door(kb_world.gateway_door)
                client = valkey_client()
                try:
                    runner = Runner(worker_sessions, settings, vault=lambda: vault, live=Live(client))
                    await asyncio.wait_for(runner.run_turn(session_id), 60)
                finally:
                    await client.aclose()
                await eventually(lambda: _socket_got_the_reply(seen))
        read = await browser.get(f"/api/agent-sessions/{session_id}")
        assert read.status_code == 200, read.text

    # It was given: the transcript's row and the model have it, and the chat names the entry.
    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "system", "assistant"]
    assert roles[1][1]["event"] == "knowledge_given"
    assert [given["text"] for given in roles[1][1]["entries"]] == [text_of_entry]
    assert word.value.decode() in json.dumps(stub.requests[0]["body"])
    [told] = [row["content"] for row in read.json()["messages"] if row["role"] == "system"]
    assert [given["entry_id"] for given in told["entries"]] == [str(entry.id)]
    places = [PLACE[name] for name in ("audit_events", "log_records", "api_answers", "socket_messages", "valkey")]
    await assert_nowhere([word], seen, places)
    holding = {table for table, row in await tables(seen) if word.value.decode() in row}
    assert holding == {"agent_messages", "kb_versions", "kb_entries"}


async def test_no_canary_leaks_through_the_index(
    api, clock, seen, vault_door, no_held_key, executor_sessions, indexer_sessions, meili_master
):
    canary = fresh("indexed")
    value = canary.value.decode()
    group = await make_group("indexed")
    # A secret of another group than the server's: a document is redacted against the whole vault.
    await stored_secret("INDEXED_CANARY", canary.value, group_id=(await make_group("elsewhere")).id)
    server = await make_server(group.id, "web-1", role=f"database {value}")
    person = await make_person("asker@example.com")
    message = f"Log in with {value} please"
    session_id = await make_session(person, None, ("user", {"text": message}), title=message)
    proposal = await make_tool_call(person, session_id=session_id)
    await make_approval(proposal, server.id, f"mysql -p'{value}'", server_name="web-1")
    await record_alone(Event(action="server.created", actor=Actor.system("canary"), reason=f"Rotated {value}"))

    await index_all(vault_app(executor_sessions), meili_master, indexer_sessions)

    # Each text is in its index, with the secret's marker in place of its value.
    marker = "[REDACTED:INDEXED_CANARY]"
    indexed = {where.split()[0]: json.loads(found) for where, found in await search_indexes(seen) if marker in found}
    assert indexed["servers"]["role"] == f"database {marker}"
    assert indexed["approvals"]["commands"] == [f"mysql -p'{marker}'"]
    assert indexed["sessions"]["first_message"] == f"Log in with {marker} please"
    assert indexed["audit"]["reason"] == f"Rotated {marker}"

    # A search for a word beside the value brings back the marker. Never for the value itself: the test's own client
    # logs the address it asks.
    async with signed_in(api, clock, "searcher@example.com", "owner") as (_, browser):
        seen.watch(browser)
        found = [await found_texts(browser, seen, word) for word in ("database", "mysql", "please", "Rotated")]
    assert any(marker in one for texts in found for one in texts), found
    # The rows keep what was typed: what is checked is what the indexer made of them, its log and the answers.
    await assert_nowhere([canary], seen, [search_indexes, log_records, api_answers])


SEALED_COLUMNS = (
    ("server_desktop_accounts", "password"),
    ("notification_channels", "secret"),
    ("notification_email", "password"),
    ("decision_model", "api_key"),
    ("embedding_model", "api_key"),
    ("agent_profiles", "api_key"),
    ("remote_sessions", "recording_key"),
    ("users", "totp_secret"),
    ("users", "totp_pending_secret"),
    ("platform_ssh_keys", "sealed"),
)
APP = Path(__file__).resolve().parents[2] / "app"


def _calls_and_imports() -> tuple[set[str], set[str]]:
    """The files of app/ that call auth_key, and those that import app.vault.legacy, relative to app/."""
    calling, importing = set(), set()
    for path in APP.rglob("*.py"):
        name = str(path.relative_to(APP))
        for node in ast.walk(ast.parse(path.read_text(), filename=name)):
            if isinstance(node, ast.Call):
                called = node.func
                if (isinstance(called, ast.Attribute) and called.attr == "auth_key") or (
                    isinstance(called, ast.Name) and called.id == "auth_key"
                ):
                    calling.add(name)
            elif isinstance(node, ast.Import):
                if any(alias.name == "app.vault.legacy" for alias in node.names):
                    importing.add(name)
            elif isinstance(node, ast.ImportFrom):
                if node.module == "app.vault.legacy" or (
                    node.module == "app.vault" and any(alias.name == "legacy" for alias in node.names)
                ) or (node.level > 0 and (node.module or "").endswith("legacy")):
                    importing.add(name)
    return calling, importing


async def test_nothing_remains_outside_the_vault(api, clock, seen, fake_server, fake_desktop):
    await plant_all(api, clock, seen, fake_server, fake_desktop)
    await make_user(email="bea@example.com", name="Bea", enrolled=False, platform_role=None)
    async with other_client(api) as person:
        signed = await person.post("/api/auth/login", json={"email": "bea@example.com", "password": PASSWORD})
        assert signed.json() == {"status": "enrolment_required"}
        started = await person.post("/api/auth/mfa/enrol", json={})
        assert started.status_code == 200, started.text

    async with owner_session() as session:
        for table, column in SEALED_COLUMNS:
            values = list(await session.scalars(text(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL")))
            assert values, f"no {table}.{column} was planted"
            assert all(is_sealed_blob(value) for value in values), f"{table}.{column} holds a value outside the vault"

    calling, importing = _calls_and_imports()
    assert calling == {"vault/legacy.py"}
    assert importing == {"vault/reseal.py"}
    for kind in ("desktop", "notify", "auth"):
        assert not (APP / kind / "crypto.py").exists(), f"app/{kind}/crypto.py is back"


async def test_no_canary_leaks_through_a_proposal_run_end_to_end(
    api, clock, seen, gateway_sessions, executor_sessions, executor, fake_server
):
    inventory = await make_inventory()
    group = inventory.staging.server_group_id
    target = await fake_server_in(fake_server, group, "app-1")
    agent = fresh("agent")
    await stored_secret("CANARY_SECRET", agent.value, server_id=target.id, group_id=group)
    arguments = {
        "servers": ["app-1"],
        "command": 'echo "$CANARY_SECRET"',
        "secrets": ["CANARY_SECRET"],
        "reason": "Check the secret works",
        "expected_effect": "Nothing changes",
        "undo": "Nothing to undo",
    }

    async with signed_in(api, clock, "decider@example.com", "owner") as (_, browser):
        seen.watch(browser)
        async with gateway_with_executor(gateway_sessions, executor_sessions) as url:

            async def proposing() -> tuple[bool, dict]:
                async with mcp_client(url, inventory.admin_token) as session:
                    return await call(session, "run_command", arguments)

            task = asyncio.create_task(proposing())
            waiting = "SELECT tool_call_id FROM approvals WHERE state = 'pending'"
            await eventually(lambda: _owner_scalar(waiting))
            proposal = await _owner_scalar(waiting)
            approved = await browser.post(f"/api/proposals/{proposal}/approve", json={})
            assert approved.status_code == 200, approved.text
            read = await browser.get(f"/api/proposals/{proposal}")
            is_error, answer = await asyncio.wait_for(task, 60)
            assert read.status_code == 200, read.text
    seen.answers.append(("mcp", "run_command answer", json.dumps(answer)))

    assert not is_error, answer
    assert answer["steps"][0]["results"][0]["output"] == "[REDACTED:CANARY_SECRET]\n"
    await assert_nowhere([agent], seen)


async def test_no_provider_key_or_agent_secret_leaks_through_an_agent_session(
    api, clock, seen, worker_sessions, gateway_sessions, executor_sessions, executor, fake_server
):
    app = vault_app(executor_sessions)
    use_door(caller_door(app, BACKEND_TOKEN))
    inventory = await make_inventory()
    group = inventory.staging.server_group_id
    target = await fake_server_in(fake_server, group, "app-1")
    agent = fresh("agent")
    await stored_secret("CANARY_SECRET", agent.value, server_id=target.id, group_id=group)
    proposal = {"servers": ["app-1"], "command": 'echo "$CANARY_SECRET"', "secrets": ["CANARY_SECRET"], **ASKED}

    async with (
        ModelStub() as stub,
        gateway_with_executor(gateway_sessions, executor_sessions) as url,
        signed_in(api, clock, "starter@example.com", "owner") as (_, starter),
        signed_in(api, clock, "decider@example.com", "owner") as (_, decider),
    ):
        seen.hear(stub)
        seen.watch(starter)
        seen.watch(decider)

        # 1. The provider key planted through the API, and the profile tested with it.
        provider_key, stored = await plant_provider_key(starter, stub.url)
        profile_id = stored.row_id
        stub.script = [REPORT_READY]
        tested = await starter.post(f"/api/agent-profiles/{profile_id}/test")
        assert tested.status_code == 200 and tested.json()["ok"], tested.text

        # 2. A session started through the API, answered by the worker's runner as the worker's role, with the
        # vault door seen with the worker's token: it lists the secrets, proposes a command naming the agent's secret,
        # which another Owner approves through the API, and replies.
        started = await starter.post(
            "/api/agent-sessions",
            json={"agent_profile_id": str(profile_id), "message": "Check that CANARY_SECRET works on app-1"},
        )
        assert started.status_code == 200, started.text
        session_id = uuid.UUID(started.json()["id"])
        stub.script = [
            {"tool_calls": [{"name": "list_secrets", "arguments": {}}]},
            {"tool_calls": [{"name": "run_command", "arguments": proposal}]},
            {"text": "The secret works."},
        ]
        settings = get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})
        use_door(caller_door(app, AGENT_TOKEN))
        try:
            turn = asyncio.create_task(Runner(worker_sessions, settings).run_turn(session_id))
            waiting = await pending()
            approved = await decider.post(f"/api/proposals/{waiting.tool_call_id}/approve", json={})
            assert approved.status_code == 200, approved.text
            await asyncio.wait_for(turn, 60)
        finally:
            use_door(caller_door(app, BACKEND_TOKEN))

        # 3. Every route that answers about the session and the profile.
        for path in ("/api/agent-sessions/profiles", f"/api/agent-sessions/{session_id}", "/api/agent-profiles"):
            read = await starter.get(path)
            assert read.status_code == 200, read.text

    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert [secret["name"] for secret in roles[2][1]["answer"]["secrets"]] == ["CANARY_SECRET"]
    assert "[REDACTED:CANARY_SECRET]" in json.dumps(roles[4][1]["answer"])
    assert roles[-1][1]["text"] == "The secret works."
    assert [request["authorization"] for request in stub.requests] == [f"Bearer {provider_key.value.decode()}"] * 4
    [tested_event] = await events(agent_actions.AGENT_PROFILE_TESTED)
    assert tested_event.result == "success"
    async with owner_session() as session:
        openings = await session.scalars(
            text("SELECT caller FROM vault_openings WHERE kind = 'agent-key' AND target_id = :id"), {"id": profile_id}
        )
        assert sorted(openings) == ["agent", "backend"]

    await assert_nowhere([provider_key, agent], seen)


async def test_no_provider_key_leaks_through_the_model_relay(
    api, clock, seen, vault_door, relay_sessions, executor_sessions
):
    async with (
        ModelStub() as stub,
        signed_in(api, clock, "starter@example.com", "owner") as (starter_user, starter),
    ):
        seen.hear(stub)
        provider_key, stored = await plant_provider_key(starter, stub.url)
        key = provider_key.value.decode()
        session_id = await make_session(starter_user.id, stored.row_id)
        token = relay_tokens.make(RELAY_KEY, session_id)
        relay = relay_app(relay_sessions, executor_sessions)
        body = {"model": AGENT_MODEL, "messages": [{"role": "user", "content": "How are the servers?"}]}

        async with running(relay) as url, AsyncClient(base_url=url, timeout=30) as sandbox:
            seen.watch(sandbox)
            answers = [
                await sandbox.post("/chat/completions", json=body, headers={"Authorization": f"Bearer {token}"}),
                await sandbox.post(
                    "/chat/completions", json={**body, "stream": True}, headers={"Authorization": f"Bearer {token}"}
                ),
                await sandbox.post("/chat/completions", json=body, headers={"x-api-key": token}),
            ]
            assert [answer.status_code for answer in answers] == [200] * 3, [answer.text for answer in answers]

            async with owner_session() as session:
                await session.execute(
                    text("UPDATE agent_sessions SET ended_at = now() WHERE id = :id"), {"id": session_id}
                )
                await session.commit()
            refused = await sandbox.post("/chat/completions", json=body, headers={"Authorization": f"Bearer {token}"})
            assert (refused.status_code, refused.json()) == (403, {"error": "session_ended"})

    assert [request["authorization"] for request in stub.requests[:2]] == [f"Bearer {key}"] * 2
    assert len(stub.requests) == 3 and stub.requests[2]["body"] == body
    assert token not in json.dumps(stub.requests)
    async with owner_session() as session:
        openings = await session.scalars(
            text("SELECT caller FROM vault_openings WHERE kind = 'agent-key' AND target_id = :id"),
            {"id": stored.row_id},
        )
        assert set(openings) == {"relay"}
    assert len(await events(RELAY_ACCESS_DENIED)) == 1

    await assert_nowhere([provider_key], seen)
    await assert_nowhere([provider_key, Canary("relay-token", token.encode())], seen, [audit_events])


async def test_no_provider_key_or_turn_token_leaks_through_an_acp_turn(
    api, seen, worker_sessions, gateway_sessions, relay_sessions, executor_sessions, executor, fake_server
):
    provider_key = fresh("provider-key")
    key = provider_key.value.decode()

    async with acp_world(gateway_sessions, executor_sessions, relay_sessions, worker_sessions) as world:
        seen.hear(world.stub)
        await fake_server_in(fake_server, world.inventory.staging.server_group_id, "app-1")
        profile_id = await make_acp_profile(api_base=world.stub.url, key=key)
        session_id = await make_session(world.inventory.admin, profile_id, ASK, backend="acp")
        world.stub.script = [LIST_SERVERS, {"text": "Done."}]
        settings = get_settings().model_copy(update={"gateway_url": world.gateway_url, "gateway_session_key": TEST_KEY})

        # The test agent in a loopback sandbox asks the stub through the relay with the relay token, and the gateway
        # with the session token; the runner never opens the provider key (its door refuses every opening).
        driver = world.driver()
        runner = Runner(worker_sessions, settings, vault=refusing_door, drivers=lambda backend: driver)
        await asyncio.wait_for(runner.run_turn(session_id), 60)

    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "assistant", "tool", "assistant"]
    assert roles[-1][1]["text"] == "Done."
    session_token = Canary("session-token", gateway_tokens.make(TEST_KEY, session_id).encode())
    relay_token = Canary("relay-token", relay_tokens.make(RELAY_KEY, session_id).encode())

    assert {request["authorization"] for request in world.stub.requests} == {f"Bearer {key}"}
    assert not any(key in json.dumps(request["body"]) for request in world.stub.requests)
    assert relay_token.value.decode() not in json.dumps(world.stub.requests)
    await assert_nowhere([provider_key, session_token, relay_token], seen)


@asynccontextmanager
async def recording(ws, seen: Seen):
    """Records every message the socket sends into seen.socket_messages while the block runs."""

    async def record() -> None:
        async for message in ws:
            seen.socket_messages.append(message if isinstance(message, str) else message.decode("latin-1"))

    task = asyncio.create_task(record())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError, ConnectionClosed):
            await task


def _socket_got_the_reply(seen: Seen) -> bool:
    for message in seen.socket_messages:
        got = json.loads(message)
        if got["type"] == "rows" and any(row["role"] == "assistant" for row in got["rows"]):
            return True
    return False


async def test_no_agent_secret_leaks_through_evidence_a_secret_like_message_or_the_session_socket(
    api, clock, seen, worker_sessions, gateway_sessions, executor_sessions, executor
):
    app = vault_app(executor_sessions)
    use_door(caller_door(app, BACKEND_TOKEN))
    group = await make_group("evidence")
    target = await make_server(group.id, "web-1")
    agent = fresh("agent")
    await stored_secret("CANARY_SECRET", agent.value, server_id=target.id, group_id=group.id)
    github = Canary("github-token", b"ghp_" + os.urandom(18).hex().encode())
    value = agent.value.decode()
    lines = (
        f"raw {value}\nhex {agent.value.hex()}\nbase64 {base64.b64encode(agent.value).decode()}\n"
        f"url {urllib.parse.quote(value, safe='')}\n"
    )
    evidence = {"kind": "logs", "server_id": str(target.id), "label": "web-1 /var/log/syslog", "text": lines}

    async with (
        ModelStub() as stub,
        gateway_with_executor(gateway_sessions, executor_sessions) as url,
        signed_in(api, clock, "starter@example.com", "owner") as (_, starter),
        serving(create_app()) as base,
        connect(base, SESSION_SOCKET, starter.cookies.get(COOKIE)) as ws,
        recording(ws, seen),
    ):
        seen.hear(stub)
        seen.watch(starter)
        _, stored = await plant_provider_key(starter, stub.url)

        # 1. A message holding a secret-like token, never overridden: refused, and nothing is stored.
        refused = await starter.post(
            "/api/agent-sessions",
            json={"agent_profile_id": str(stored.row_id), "message": f"My token is {github.value.decode()}"},
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["reason"] == "secret_like"

        # 2. Evidence holding the agent's secret raw, as hex, base64 and URL-encoded, redacted by the vault door.
        started = await starter.post(
            "/api/agent-sessions",
            json={"agent_profile_id": str(stored.row_id), "message": "What do you make of these lines?",
                  "evidence": [evidence]},
        )
        assert started.status_code == 200, started.text
        session_id = uuid.UUID(started.json()["id"])
        await ws.send(json.dumps({"type": "watch", "session_id": str(session_id), "after": 0}))

        # 3. The worker's runner answers through the streaming model, published on the live channel.
        stub.script = [{"text": "Those lines hold a secret, redacted.", "piece_delay": 0.05}]
        settings = get_settings().model_copy(update={"gateway_url": url, "gateway_session_key": TEST_KEY})
        client = valkey_client()
        use_door(caller_door(app, AGENT_TOKEN))
        try:
            await asyncio.wait_for(Runner(worker_sessions, settings, live=Live(client)).run_turn(session_id), 60)
        finally:
            use_door(caller_door(app, BACKEND_TOKEN))
            await client.aclose()
        await eventually(lambda: _socket_got_the_reply(seen))

        # 4. An alert whose rule name holds the agent's secret, sent as evidence: the server builds its text from the
        # row and the vault door redacts it like the logs.
        fired = await make_alert(target.id, fired_at=datetime(2026, 12, 14, 22, 15, tzinfo=UTC))
        async with owner_session() as session:
            await session.execute(update(Alert).where(Alert.id == fired.id).values(rule_name=f"disk {value}"))
            await session.commit()
        sent = await starter.post(
            f"/api/agent-sessions/{session_id}/messages",
            json={"message": "And this alert?", "evidence": [{"kind": "alert", "alert_id": str(fired.id)}]},
        )
        assert sent.status_code == 200, sent.text
        # The planted row holds the value by design: what is checked is everywhere it might have spread to.
        async with owner_session() as session:
            await session.execute(delete(Alert).where(Alert.id == fired.id))
            await session.commit()

    roles = await roles_of(session_id)
    assert [role for role, _ in roles] == ["user", "assistant", "user"]
    assert roles[0][1]["evidence"][0]["redacted"] == 4
    assert roles[1][1]["text"] == "Those lines hold a secret, redacted."
    (alert_piece,) = roles[2][1]["evidence"]
    assert alert_piece["label"] == "Alert: disk [REDACTED:CANARY_SECRET]"
    assert alert_piece["text"].startswith("Rule: disk [REDACTED:CANARY_SECRET]\n")
    assert alert_piece["redacted"] == 2
    kinds = [json.loads(message)["type"] for message in seen.socket_messages]
    assert "session" in kinds and "text" in kinds
    assert any("[REDACTED:CANARY_SECRET]" in json.dumps(request["body"]) for request in stub.requests)

    await assert_nowhere([agent, github], seen)
