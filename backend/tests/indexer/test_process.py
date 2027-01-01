"""The indexer's process: the start makes both keys and drops the master key before the indexer runs, one indexer works
at a time, a turn that fails is no end, and the heartbeat tells whether turns still end. The child processes run as the
indexer's database role against a real Meilisearch and the vault door over HTTP. No assert compares a key's value, as
pytest would print it: names and booleans only."""

import asyncio
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import httpx
import pytest
from auth_helpers import make_group, make_server
from gateway_helpers import running
from indexer_helpers import found, outbox
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from vault_door_helpers import INDEXER_TOKEN, vault_app

from app.audit import AuditChainBusy
from app.core.config import get_settings
from app.indexer import __main__ as process
from app.indexer import health, start
from app.indexer.outbox import Outbox
from app.kb.loops import INDEXER as INDEXER_LOCK
from app.kb.loops import one_at_a_time
from app.search.client import Meili, MeiliForbidden, MeiliUnavailable
from app.search.keys import INDEXER, KEYS, SEARCH, value
from app.vault.door import VaultUnavailable

BACKEND = Path(__file__).resolve().parents[2]
WRONG_KEY = "a-master-key-that-meilisearch-does-not-know"


async def until(check: Callable[[], Awaitable[bool]], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not await check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


def make_old(heartbeat: Path) -> None:
    old = time.time() - 60
    os.utime(heartbeat, (old, old))


@pytest.fixture
def heartbeat(tmp_path) -> Path:
    return tmp_path / "heartbeat"


def is_healthy(heartbeat: Path) -> Callable[[], Awaitable[bool]]:
    async def check() -> bool:
        return health.healthy(heartbeat)

    return check


def finds(index: str, q: str) -> Callable[[], Awaitable[bool]]:
    async def check() -> bool:
        try:
            return bool(await found(index, q))
        except Exception:  # the index or the key is not there yet
            return False

    return check


# The keys


async def rights(master: Meili) -> dict[str, tuple[list[str], list[str]] | None]:
    """What each key may do and in which indexes, None for a key that is not there."""
    held = {name: await master.key(key.uid) for name, key in KEYS.items()}
    return {name: key and (sorted(key["actions"]), sorted(key["indexes"])) for name, key in held.items()}


async def forget_keys(master: Meili) -> None:
    for key in KEYS.values():
        if await master.key(key.uid) is not None:
            await master.delete_key(key.uid)


WANTED = {name: (sorted(key.actions), sorted(key.indexes)) for name, key in KEYS.items()}


async def test_ensure_keys_creates_both_keys_and_changes_nothing_the_second_time(meili_master):
    await forget_keys(meili_master)

    await start.ensure_keys(meili_master)

    assert await rights(meili_master) == WANTED
    made = [(await meili_master.key(key.uid))["createdAt"] for key in KEYS.values()]

    await start.ensure_keys(meili_master)

    assert [(await meili_master.key(key.uid))["createdAt"] for key in KEYS.values()] == made


@pytest.mark.parametrize("other", [{"actions": ["search", "documents.add"]}, {"indexes": ["servers"]}])
async def test_ensure_keys_replaces_a_key_with_other_rights(meili_master, other):
    await forget_keys(meili_master)
    await meili_master.create_key(SEARCH.body() | other)

    await start.ensure_keys(meili_master)

    assert await rights(meili_master) == WANTED


async def test_the_start_waits_for_meilisearch_and_keeps_the_heartbeat_fresh(meili_master, heartbeat):
    await forget_keys(meili_master)
    answering = httpx.AsyncHTTPTransport()
    healthy_at_each_try = []

    async def answer(request: httpx.Request) -> httpx.Response:
        if len(healthy_at_each_try) < 3:
            healthy_at_each_try.append(health.healthy(heartbeat))
            if heartbeat.exists():
                make_old(heartbeat)
            raise httpx.ConnectError("connection refused", request=request)
        return await answering.handle_async_request(request)

    meili = Meili(
        os.environ["TEST_MEILI_URL"], os.environ["TEST_MEILI_MASTER_KEY"], transport=httpx.MockTransport(answer)
    )
    try:
        await start.wait_for_keys(meili, heartbeat, pause=0.01)
    finally:
        await meili.close()

    assert healthy_at_each_try == [True, True, True]
    assert await rights(meili_master) == WANTED


# The child process


@asynccontextmanager
async def started(
    heartbeat: Path, module: str = "app.indexer.start", *, code: str | None = None, **variables: str | None
):
    """The process, and a function that returns what it printed so far. It runs `module`, or `code` in its place. It
    gets the variables of its container, with `variables` over them (None leaves one out), and none of the tests'
    own."""
    env = {
        name: held
        for name, held in os.environ.items()
        if not name.startswith(("TEST_", "DATABASE_", "MEILI_", "VAULT_", "AUTH_"))
    }
    env |= {
        "DATABASE_URL": os.environ["DATABASE_INDEXER_URL"],
        "MEILI_URL": os.environ["TEST_MEILI_URL"],
        "MEILI_MASTER_KEY": os.environ["TEST_MEILI_MASTER_KEY"],
        "VAULT_TOKEN": INDEXER_TOKEN,
        "INDEXER_HEARTBEAT_FILE": str(heartbeat),
    }
    env = {name: held for name, held in (env | variables).items() if held is not None}
    printed = heartbeat.with_name("printed")
    with printed.open("wb") as output:
        child = await asyncio.create_subprocess_exec(
            sys.executable, *(("-m", module) if code is None else ("-c", code)),
            cwd=BACKEND, env=env, stdout=output, stderr=output,
        )
    try:
        yield child, printed.read_text
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


def holds_a_key(printed: str, master_key: str) -> bool:
    return any(key in printed for key in (master_key, *(value(master_key, key) for key in KEYS.values())))


async def test_the_started_process_holds_its_key_and_not_the_master_key(
    clean_search, vault_door, meili_master, executor_sessions, heartbeat
):
    await forget_keys(meili_master)
    group = await make_group("Web")
    await make_server(group.id, "web-01")
    master_key = os.environ["TEST_MEILI_MASTER_KEY"]

    async with running(vault_app(executor_sessions)) as door_url:
        async with started(heartbeat, VAULT_DOOR_URL=door_url) as (child, printed):
            await until(finds("servers", "web-01"))

            environ = Path(f"/proc/{child.pid}/environ").read_bytes()
            names = {line.split(b"=")[0].decode() for line in environ.split(b"\0") if line}
            has_the_master_key = master_key.encode() in environ
            has_its_own_key = value(master_key, INDEXER).encode() in environ
            assert "MEILI_KEY" in names
            assert "MEILI_MASTER_KEY" not in names
            assert has_its_own_key and not has_the_master_key

            # A change made while it runs, then a clean end.
            await make_server(group.id, "db-07")
            await until(finds("servers", "db-07"), timeout=10)
            assert health.healthy(heartbeat)
            child.send_signal(signal.SIGTERM)
            status = await asyncio.wait_for(child.wait(), 10)

            printed_a_key = holds_a_key(printed(), master_key)
            assert status == 0
            assert "The indexer stopped." in printed()
            assert "HTTP Request" not in printed()
            assert not printed_a_key


@pytest.mark.parametrize("name", ["MEILI_MASTER_KEY", "MEILI_URL"])
@pytest.mark.parametrize("held", [None, ""])
async def test_the_start_ends_without_a_variable_it_needs(heartbeat, name, held):
    async with started(heartbeat, **{name: held}) as (child, printed):
        status = await asyncio.wait_for(child.wait(), 30)

        printed_a_key = holds_a_key(printed(), os.environ["TEST_MEILI_MASTER_KEY"])
        assert status == 1
        assert f"{name} is not set" in printed()
        assert not printed_a_key


async def test_the_start_ends_with_a_wrong_master_key(meili_master, heartbeat):
    async with started(heartbeat, MEILI_MASTER_KEY=WRONG_KEY) as (child, printed):
        status = await asyncio.wait_for(child.wait(), 30)

        printed_a_key = holds_a_key(printed(), WRONG_KEY)
        assert status == 1
        assert "Meilisearch refused MEILI_MASTER_KEY: restart meilisearch, backend and indexer" in printed()
        assert "Traceback" not in printed()
        assert not printed_a_key


async def test_a_start_that_waits_for_meilisearch_is_healthy_and_ends_on_sigterm(heartbeat):
    async with started(heartbeat, MEILI_URL="http://127.0.0.1:9") as (child, printed):  # nothing listens there
        await until(is_healthy(heartbeat))
        make_old(heartbeat)
        await until(is_healthy(heartbeat), timeout=10)
        assert child.returncode is None

        child.send_signal(signal.SIGTERM)
        assert await asyncio.wait_for(child.wait(), 10) == 0
        assert "Traceback" not in printed()


# The start, whose first attempt to connect gets SIGTERM in the middle and then never ends.
STOPPED_WHILE_CONNECTING = """
import asyncio, os, signal
from app.indexer import start

async def sock_connect(self, sock, address):
    print("connecting", flush=True)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.sleep(3600)

asyncio.SelectorEventLoop.sock_connect = sock_connect
start.main()
"""


async def test_a_start_ends_on_sigterm_in_the_middle_of_a_connection_attempt(heartbeat):
    # An exception raised there, as by sys.exit() in a signal handler, goes through the libraries' own error handling.
    async with started(heartbeat, code=STOPPED_WHILE_CONNECTING, MEILI_URL="http://127.0.0.1:9") as (child, printed):
        await until(is_healthy(heartbeat))
        status = await asyncio.wait_for(child.wait(), 5)  # the attempt itself would time out after 10 seconds

        assert (status, printed()) == (0, "connecting\n")


async def test_the_indexer_does_not_run_without_its_own_key(heartbeat):
    async with started(heartbeat, module="app.indexer") as (child, printed):
        assert await asyncio.wait_for(child.wait(), 30) == 1
        assert "MEILI_KEY is not set" in printed()


# The loop


@pytest.mark.parametrize(
    "error",
    [
        MeiliUnavailable("unreachable"),
        VaultUnavailable("the vault door did not answer"),
        OperationalError("SELECT 1", {}, Exception("the server closed the connection")),
        ConnectionRefusedError(),
        AuditChainBusy("the audit chain stayed locked for 5s"),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_work_keeps_turning_after_an_error(search, indexer_sessions, monkeypatch, caplog, error):
    stop = asyncio.Event()
    pulse = process.Pulse(turned=0.0)
    turns = []

    async def drain(self, beside=frozenset()) -> int:
        turns.append(pulse.turned)
        if len(turns) == 1:
            raise error
        stop.set()
        return 0

    monkeypatch.setattr(Outbox, "drain", drain)

    await asyncio.wait_for(process.work(stop, indexer_sessions, search, pulse, pause=0.01), 20)

    assert len(turns) == 2
    assert 0.0 == turns[0] < turns[1] <= pulse.turned  # the turn that failed ended too
    assert [record.getMessage() for record in caplog.records if record.name == "app.indexer"] == [
        f"The indexer's turn failed ({type(error).__name__}), trying again"
    ]


async def test_work_ends_when_meilisearch_refuses_its_key(search, indexer_sessions):
    refused = Meili(os.environ["TEST_MEILI_URL"], WRONG_KEY)
    try:
        with pytest.raises(MeiliForbidden):
            await asyncio.wait_for(process.work(asyncio.Event(), indexer_sessions, refused, process.Pulse()), 20)
    finally:
        await refused.close()


@pytest.fixture
def settings(search, heartbeat, monkeypatch):
    """The indexer's settings, with short pauses."""
    monkeypatch.setattr(process, "BEAT_EVERY", 0.05)
    monkeypatch.setattr(process, "LOCK_EVERY", 0.05)
    return get_settings().model_copy(
        update={
            "meili_url": os.environ["TEST_MEILI_URL"],
            "meili_key": value(os.environ["TEST_MEILI_MASTER_KEY"], INDEXER),
            "indexer_heartbeat_file": str(heartbeat),
        }
    )


@asynccontextmanager
async def serving(settings, sessions):
    """serve() while the block runs. It has to end by itself once it is told to stop."""
    stop = asyncio.Event()
    task = asyncio.create_task(process.serve(stop, settings, sessions))
    try:
        yield task
        stop.set()
        await asyncio.wait_for(task, 10)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_second_indexer_drains_nothing_and_is_healthy(settings, indexer_sessions, heartbeat, monkeypatch):
    monkeypatch.setattr(process, "STUCK_AFTER", 1.0)
    group = await make_group("Web")
    await make_server(group.id, "web-01")
    waiting = await outbox()

    async with one_at_a_time(indexer_sessions, INDEXER_LOCK) as held:
        assert held
        async with serving(settings, indexer_sessions) as task:
            await asyncio.sleep(1.5)  # longer than STUCK_AFTER
            make_old(heartbeat)
            await until(is_healthy(heartbeat), timeout=5)
            assert not task.done()
            assert waiting and await outbox() == waiting


async def test_a_waiting_indexer_works_once_the_first_has_ended(settings, indexer_sessions, heartbeat):
    group = await make_group("Web")
    await make_server(group.id, "web-01")
    async with AsyncExitStack() as first:
        assert await first.enter_async_context(one_at_a_time(indexer_sessions, INDEXER_LOCK))
        async with serving(settings, indexer_sessions):
            await until(is_healthy(heartbeat))
            assert await outbox()
            await first.aclose()
            await until(finds("servers", "web-01"))

    async with one_at_a_time(indexer_sessions, INDEXER_LOCK) as free:
        assert free


async def test_the_indexer_ends_when_it_loses_its_lock(settings, indexer_sessions, heartbeat):
    # A database that restarts frees the lock, so another indexer could take it. Compose starts this one again.
    group = await make_group("Web")
    await make_server(group.id, "web-01")
    with pytest.raises(SQLAlchemyError):
        async with serving(settings, indexer_sessions) as task:
            await until(finds("servers", "web-01"))
            async with indexer_sessions() as db:
                ended = await db.scalar(
                    text(
                        "SELECT count(pg_terminate_backend(pid)) FROM pg_locks"
                        " WHERE locktype = 'advisory' AND classid = :key"
                    ),
                    {"key": INDEXER_LOCK},
                )
            assert ended == 1
            await asyncio.wait_for(task, 10)


# The heartbeat


async def test_the_heartbeat_stops_when_no_turn_ended_for_too_long(heartbeat, monkeypatch):
    monkeypatch.setattr(process, "BEAT_EVERY", 0.01)
    pulse = process.Pulse(turned=time.monotonic() - process.STUCK_AFTER)
    beating = asyncio.create_task(process.beat(heartbeat, pulse))
    try:
        await asyncio.sleep(0.2)
        assert not heartbeat.exists()

        pulse.turned = time.monotonic()
        await until(is_healthy(heartbeat), timeout=5)
        assert not beating.done()
    finally:
        beating.cancel()
        await asyncio.gather(beating, return_exceptions=True)


def test_healthy_follows_the_age_of_the_heartbeat(heartbeat):
    now = time.time()
    assert not health.healthy(heartbeat, now)

    heartbeat.touch()
    os.utime(heartbeat, (now - 29, now - 29))
    assert health.healthy(heartbeat, now)

    os.utime(heartbeat, (now - 31, now - 31))
    assert not health.healthy(heartbeat, now)


async def test_the_healthcheck_reads_the_indexers_heartbeat(heartbeat):
    async with started(heartbeat, module="app.indexer.health") as (child, _):
        assert await asyncio.wait_for(child.wait(), 30) == 1
    heartbeat.touch()
    async with started(heartbeat, module="app.indexer.health") as (child, _):
        assert await asyncio.wait_for(child.wait(), 30) == 0


def test_the_process_exits_non_zero_when_serve_fails(settings, monkeypatch):
    async def failing(*_) -> None:
        raise ValueError("a bug")

    monkeypatch.setattr(process, "get_settings", lambda: settings)
    monkeypatch.setattr(process, "serve", failing)

    with pytest.raises(SystemExit) as exit_:
        process.main()
    assert exit_.value.code == 1
