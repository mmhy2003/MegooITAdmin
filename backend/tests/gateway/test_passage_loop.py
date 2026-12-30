"""The gateway's loop that keeps passages ready, one pass at a time against a stub model: what it sends and stores,
when it tries again, and what a refused entry, a new version or a settings change does to it."""

import asyncio
import logging
import os
from datetime import timedelta
from types import SimpleNamespace

import pytest
from auth_helpers import make_group, make_server, make_user
from conftest import owner_session
from embedding_stub import EmbeddingStub, numbers
from kb_helpers import draft, person_author, save_as
from sqlalchemy import make_url, select, text

from app.embedding.client import EmbeddingFailed
from app.gateway import passage_loop
from app.gateway.embedding import Embedder, EmbeddingModels
from app.gateway.passage_loop import BATCH, PassageLoop
from app.kb import service
from app.kb.models import KbPassage, KbVersion
from app.kb.passages import split
from app.vault.door import VaultUnavailable
from app.vault.value import SecretValue

MODEL = "openai/embed-stub"
LONG = "\n\n".join(f"Part {n}. " + "Write down what you see. " * 36 for n in range(BATCH + 8))


class KeyDoor:
    """A stand-in for door() that gives a key, or does not answer while `silent`."""

    silent = False

    async def embedding_key(self) -> SecretValue:
        if self.silent:
            raise VaultUnavailable("the vault door did not answer for embedding-key")
        return SecretValue(b"embedding-key-of-the-loop")


async def set_model(changes: str, **values) -> None:
    """Changes the settings as the Owner's save does: updated_at moves and the loop's state is cleared."""
    async with owner_session() as session:
        await session.execute(
            text(
                f"UPDATE embedding_model SET {changes}, updated_at = clock_timestamp(), last_failure = NULL,"
                " last_failure_at = NULL, retry_at = NULL"
            ),
            values,
        )
        await session.commit()


@pytest.fixture
async def world(clean_embedding_model, vault_door, clock, gateway_sessions):
    """The loop with the model switched on at a stub, and a person who writes entries."""
    user, _ = await make_user()
    door = KeyDoor()
    async with EmbeddingStub() as stub:
        await set_model("enabled = true, model = :model, api_base = :base", model=MODEL, base=stub.url)
        loop = PassageLoop(gateway_sessions, EmbeddingModels(gateway_sessions, vault=lambda: door))
        yield SimpleNamespace(loop=loop, stub=stub, door=door, clock=clock, person=await person_author(user))


async def write(world, title: str, body: str = "The disk is full."):
    """Saves a new platform entry, a minute after the one before it."""
    world.clock.advance(minutes=1)
    fields = draft(title=title, body=body, tags=[])
    return (await save_as(world.person, service.create, None, "runbook", fields)).entry


async def rewrite(world, entry, body: str, base_version: int = 1) -> None:
    fields = draft(title=entry.title, body=body, tags=[])
    await save_as(world.person, service.change, entry.id, fields, base_version)


async def passages(entry) -> list[KbPassage]:
    async with owner_session() as session:
        query = select(KbPassage).where(KbPassage.entry_id == entry.id).order_by(KbPassage.number)
        return list(await session.scalars(query))


async def state():
    """The loop's state on the settings row: last_failure, last_failure_at and retry_at."""
    async with owner_session() as session:
        query = text("SELECT last_failure, last_failure_at, retry_at FROM embedding_model")
        return tuple((await session.execute(query)).one())


def sent(stub: EmbeddingStub) -> list[list[str]]:
    """The texts of each request since the last look."""
    texts = [request["body"]["input"] for request in stub.requests]
    stub.requests.clear()
    return texts


def titles(stub: EmbeddingStub) -> list[str]:
    """The title each request since the last look starts with."""
    return [texts[0].partition("\n\n")[0] for texts in sent(stub)]


async def test_entries_become_ready_oldest_update_first(world):
    body = "## Disk\n\n" + "Empty the disk. " * 20 + "\n\n## Web\n\n" + "Restart nginx. " * 20
    first, second = await write(world, "First", body), await write(world, "Second")
    world.clock.advance(minutes=1)
    await rewrite(world, first, body + "\n\nDone.")
    third = await write(world, "Third")
    async with owner_session() as session:
        stored = (await session.get(KbVersion, (first.id, 2))).body

    assert await world.loop.run_pass() == 3

    spans = split(stored)
    assert len(spans) == 2
    texts = [f"First\n\n{stored[start:end]}" for start, end in spans]
    assert sent(world.stub) == [["Second\n\nThe disk is full."], texts, ["Third\n\nThe disk is full."]]
    rows = await passages(first)
    assert [(row.start_at, row.end_at) for row in rows] == spans
    assert [(row.number, row.version, row.generation) for row in rows] == [(1, 2, 1), (2, 2, 1)]
    assert [list(row.embedding) for row in rows] == [pytest.approx(numbers(t)) for t in texts]
    assert len(await passages(second)) == len(await passages(third)) == 1

    assert await world.loop.run_pass() == 0
    assert sent(world.stub) == []


async def test_a_long_body_goes_in_several_requests(world):
    entry = await write(world, "Long", LONG)
    spans = split(LONG)
    assert len(spans) > BATCH

    assert await world.loop.run_pass() == 1

    requests = sent(world.stub)
    assert [len(texts) for texts in requests] == [BATCH, len(spans) - BATCH]
    assert all(each.startswith("Long\n\n") for texts in requests for each in texts)
    assert [(row.start_at, row.end_at) for row in await passages(entry)] == spans


async def test_a_new_version_replaces_the_passages(world):
    entry = await write(world, "Runbook", LONG)
    await world.loop.run_pass()
    await rewrite(world, entry, "Renew the certificate.")
    sent(world.stub)

    assert await world.loop.run_pass() == 1

    assert sent(world.stub) == [["Runbook\n\nRenew the certificate."]]
    assert [(row.number, row.version) for row in await passages(entry)] == [(1, 2)]


async def test_an_entry_deleted_during_the_call_is_dropped(world, monkeypatch):
    entry = await write(world, "Gone")

    async def embed(self, texts, timeout):
        await save_as(world.person, service.delete, entry.id)
        return [numbers(each) for each in texts]

    monkeypatch.setattr(Embedder, "embed", embed)

    assert await world.loop.run_pass() == 0
    assert await passages(entry) == []
    assert await world.loop.run_pass() == 0
    assert await state() == (None, None, None)


async def test_off_sends_nothing_and_keeps_the_passages(world):
    entry = await write(world, "Kept")
    await world.loop.run_pass()
    sent(world.stub)

    await set_model("enabled = false")
    other = await write(world, "Later")
    assert await world.loop.run_pass() == 0
    assert sent(world.stub) == []
    assert len(await passages(entry)) == 1

    await set_model("enabled = true")
    assert await world.loop.run_pass() == 1
    assert titles(world.stub) == ["Later"]
    assert len(await passages(other)) == 1


async def test_not_set_up_sends_nothing(world):
    await write(world, "Waiting")
    await set_model("enabled = false, model = NULL, api_base = NULL")
    assert await world.loop.run_pass() == 0
    assert sent(world.stub) == []


async def test_a_new_generation_prepares_every_entry_again(world):
    entries = [await write(world, "One"), await write(world, "Two")]
    await world.loop.run_pass()
    sent(world.stub)

    await set_model("model = 'openai/another', generation = 2")

    assert await world.loop.run_pass() == 2
    assert {request["body"]["model"] for request in world.stub.requests} == {"another"}
    assert titles(world.stub) == ["One", "Two"]
    assert [[row.generation for row in await passages(entry)] for entry in entries] == [[2], [2]]


FAILURES = {401: "key_refused", 429: "rate_limited", 500: "provider_error", "silent door": "vault_unavailable"}


@pytest.mark.parametrize("failure", FAILURES)
async def test_a_model_that_does_not_work_stops_the_pass_and_is_tried_later(world, failure):
    def fail(failing: bool) -> None:
        if failure == "silent door":
            world.door.silent = failing
        else:
            world.stub.status = failure if failing else 200

    for title in ("One", "Two"):
        await write(world, title)
    fail(True)
    requests = 0 if failure == "silent door" else 1

    for seconds in (30, 60, 120, 240, 300, 300):
        assert await world.loop.run_pass() == 0
        assert len(sent(world.stub)) == requests
        reason, at, retry_at = await state()
        assert (reason, at) == (FAILURES[failure], world.clock.now)
        assert (retry_at - world.clock.now).total_seconds() == seconds
        world.clock.advance(seconds=seconds - 1)
        assert await world.loop.run_pass() == 0
        assert sent(world.stub) == []
        world.clock.advance(seconds=1)

    fail(False)
    assert await world.loop.run_pass() == 2
    assert await state() == (None, None, None)

    # The next failure waits from the start again.
    await write(world, "Three")
    await set_model("enabled = true")  # the door is asked again
    fail(True)
    await world.loop.run_pass()
    assert ((await state())[2] - world.clock.now).total_seconds() == 30


async def test_a_success_makes_the_next_wait_short_again(world):
    await write(world, "One")
    world.stub.status = 500
    for seconds in (30, 60):
        await world.loop.run_pass()
        world.clock.advance(seconds=seconds)
    world.stub.status = 200
    assert await world.loop.run_pass() == 1

    await write(world, "Two")
    world.stub.status = 500
    await world.loop.run_pass()
    assert ((await state())[2] - world.clock.now).total_seconds() == 30


async def test_a_settings_change_clears_the_wait(world):
    await write(world, "One")
    world.stub.status = 401
    for seconds in (30, 60):
        await world.loop.run_pass()
        world.clock.advance(seconds=seconds)
    await world.loop.run_pass()
    assert ((await state())[2] - world.clock.now).total_seconds() == 120
    sent(world.stub)

    await set_model("enabled = true")

    assert await world.loop.run_pass() == 0
    assert len(sent(world.stub)) == 1
    assert ((await state())[2] - world.clock.now).total_seconds() == 30


async def test_a_settings_change_during_the_call_keeps_the_old_failure_out(world, monkeypatch):
    await write(world, "One")
    world.stub.status = 401
    ask = Embedder.embed

    async def embed(self, texts, timeout):
        await set_model("enabled = true")
        return await ask(self, texts, timeout)

    monkeypatch.setattr(Embedder, "embed", embed)
    await world.loop.run_pass()
    assert await state() == (None, None, None)


async def test_one_refused_entry_waits_by_itself(world):
    world.stub.refuse = "poison"
    await write(world, "One")
    refused = await write(world, "Two", "This is poison.")
    await write(world, "Three")

    assert await world.loop.run_pass() == 2
    assert titles(world.stub) == ["One", "Two", "Three"]
    assert await state() == ("refused", world.clock.now, None)

    for seconds in (30, 60, 120, 240, 300, 300):
        world.clock.advance(seconds=5)
        assert await world.loop.run_pass() == 0
        world.clock.advance(seconds=seconds - 6)
        assert await world.loop.run_pass() == 0
        assert sent(world.stub) == []
        assert (await state())[0] == "refused"
        world.clock.advance(seconds=1)
        assert await world.loop.run_pass() == 0
        assert titles(world.stub) == ["Two"]

    await rewrite(world, refused, "This is fine.")
    assert await world.loop.run_pass() == 1
    assert titles(world.stub) == ["Two"]
    assert await state() == (None, None, None)


async def test_three_refusals_in_a_row_stop_the_pass(world):
    world.stub.refuse = "poison"
    for n in range(4):
        await write(world, f"Bad {n}", "This is poison.")

    assert await world.loop.run_pass() == 0

    assert titles(world.stub) == ["Bad 0", "Bad 1", "Bad 2"]
    reason, _, retry_at = await state()
    assert reason == "refused"
    assert (retry_at - world.clock.now).total_seconds() == 30


async def test_refusals_with_a_ready_entry_between_them_do_not_stop_the_pass(world):
    world.stub.refuse = "poison"
    for title in ("Bad 0", "Bad 1", "Good", "Bad 2", "Bad 3"):
        await write(world, title, "This is poison." if title.startswith("Bad") else "This is fine.")

    assert await world.loop.run_pass() == 1
    assert len(sent(world.stub)) == 5
    assert await state() == ("refused", world.clock.now, None)


async def test_refused_entries_do_not_keep_newer_ones_from_being_sent(world):
    world.stub.refuse = "poison"
    for n in range(3):
        await write(world, f"Bad {n}", "This is poison.")
    good = await write(world, "Good")
    assert await world.loop.run_pass() == 0
    sent(world.stub)

    world.clock.advance(seconds=30)

    assert await world.loop.run_pass() == 1
    assert titles(world.stub) == ["Good", "Bad 0", "Bad 1", "Bad 2"]
    assert len(await passages(good)) == 1


def fail_on(monkeypatch, title: str, reason: str) -> None:
    """Makes each request for the entry of this title fail, as one too long for the model does."""
    ask = Embedder.embed

    async def embed(self, texts, timeout):
        numbers_of = await ask(self, texts, timeout)
        if texts[0].startswith(f"{title}\n\n"):
            raise EmbeddingFailed(reason)
        return numbers_of

    monkeypatch.setattr(Embedder, "embed", embed)


@pytest.mark.parametrize("reason", ["too_slow", "provider_error"])
async def test_an_entry_that_always_fails_does_not_keep_newer_ones_from_being_sent(world, monkeypatch, reason):
    fail_on(monkeypatch, "Bad", reason)
    await write(world, "Bad")
    good = [await write(world, title) for title in ("One", "Two", "Three")]

    assert await world.loop.run_pass() == 0
    assert titles(world.stub) == ["Bad"]
    assert await state() == (reason, world.clock.now, world.clock.now + timedelta(seconds=30))

    world.clock.advance(seconds=30)
    assert await world.loop.run_pass() == 3
    assert titles(world.stub) == ["One", "Two", "Three", "Bad"]
    assert [len(await passages(entry)) for entry in good] == [1, 1, 1]
    assert await state() == (reason, world.clock.now, world.clock.now + timedelta(seconds=60))


@pytest.mark.parametrize("reason", ["too_slow", "provider_error"])
async def test_a_failure_stays_saved_while_its_entry_waits(world, monkeypatch, reason):
    monkeypatch.setattr(passage_loop, "PASS_ENTRIES", 1)
    fail_on(monkeypatch, "Bad", reason)
    await write(world, "Bad")
    await world.loop.run_pass()
    await write(world, "Good")
    sent(world.stub)

    assert await world.loop.run_pass() == 1

    assert titles(world.stub) == ["Good"]
    assert (await state())[0] == reason


async def test_a_model_that_works_again_clears_its_failure_while_a_refused_entry_waits(world):
    world.stub.refuse = "poison"
    await write(world, "Bad", "This is poison.")
    for seconds in (30, 60):
        await world.loop.run_pass()
        world.clock.advance(seconds=seconds)
    await world.loop.run_pass()  # the refused entry now waits for two minutes
    await write(world, "Good")
    world.stub.status = 401
    await world.loop.run_pass()
    assert (await state())[0] == "key_refused"

    world.stub.status = 200
    world.clock.advance(seconds=30)

    assert await world.loop.run_pass() == 1
    assert await state() == (None, None, None)


async def test_an_answer_out_of_shape_stores_nothing(world):
    entry = await write(world, "One")
    world.stub.answer = {"object": "list", "data": [], "usage": {"prompt_tokens": 1, "total_tokens": 1}}
    assert await world.loop.run_pass() == 0
    assert await passages(entry) == []
    assert await state() == ("out_of_shape", world.clock.now, None)


async def test_requests_with_uneven_lengths_store_nothing(world, monkeypatch):
    entry = await write(world, "Long", LONG)

    async def embed(self, texts, timeout):
        return [[1.0] * len(texts) for _ in texts]  # another length for the second, shorter request

    monkeypatch.setattr(Embedder, "embed", embed)
    assert await world.loop.run_pass() == 0
    assert await passages(entry) == []
    assert (await state())[0] == "out_of_shape"


async def test_a_version_saved_during_the_call_throws_the_result_away(world, monkeypatch):
    entry = await write(world, "Runbook", "The old text.")

    async def embed(self, texts, timeout):
        await rewrite(world, entry, "The new text.")
        return [numbers(each) for each in texts]

    with monkeypatch.context() as patched:
        patched.setattr(Embedder, "embed", embed)
        assert await world.loop.run_pass() == 0
    assert await passages(entry) == []

    assert await world.loop.run_pass() == 1
    assert sent(world.stub) == [["Runbook\n\nThe new text."]]
    assert [row.version for row in await passages(entry)] == [2]


async def test_a_generation_raised_during_the_call_throws_the_result_away(world, monkeypatch):
    entries = [await write(world, "One"), await write(world, "Two")]
    calls = []

    async def embed(self, texts, timeout):
        calls.append(texts)
        await set_model("generation = generation + 1")
        return [numbers(each) for each in texts]

    monkeypatch.setattr(Embedder, "embed", embed)
    assert await world.loop.run_pass() == 0
    assert len(calls) == 1  # the pass ends: the next one reads the new settings
    assert [await passages(entry) for entry in entries] == [[], []]


async def test_no_transaction_is_open_during_the_call(world, monkeypatch):
    await write(world, "One")
    role = make_url(os.environ["DATABASE_GATEWAY_URL"]).username
    open_now = []

    async def embed(self, texts, timeout):
        async with owner_session() as session:
            query = text("SELECT count(*) FROM pg_stat_activity WHERE usename = :role AND xact_start IS NOT NULL")
            open_now.append(await session.scalar(query, {"role": role}))
        return [numbers(each) for each in texts]

    monkeypatch.setattr(Embedder, "embed", embed)
    assert await world.loop.run_pass() == 1
    assert open_now == [0]


async def test_the_log_tells_the_reason_and_no_text(world, caplog):
    caplog.set_level(logging.DEBUG, logger="app.gateway")
    await write(world, "Canary title", "Canary body.")
    world.stub.status = 500
    await world.loop.run_pass()
    messages = [record.getMessage() for record in caplog.records if record.name == "app.gateway"]
    assert messages == ["the passage loop stopped its pass reason=provider_error"]
    assert "Canary" not in caplog.text


async def test_the_loop_goes_on_after_an_error(monkeypatch, caplog):
    monkeypatch.setattr(passage_loop, "EVERY_SECONDS", 0.01)
    loop = PassageLoop(None, SimpleNamespace())
    again = asyncio.Event()
    passes = 0

    async def run_pass():
        nonlocal passes
        passes += 1
        if passes == 1:
            raise OSError("canary text of the error")
        again.set()

    monkeypatch.setattr(loop, "run_pass", run_pass)
    task = asyncio.create_task(loop.run())
    try:
        await asyncio.wait_for(again.wait(), 5)
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "OSError" in caplog.text
    assert "canary" not in caplog.text


async def test_an_entry_with_empty_notes_is_never_embedded(world):
    group = await make_group("staging")
    server = await make_server(group.id, "web-01")
    notes = {"title": "About web-01", "tags": [], "server_ids": [server.id]}
    values = draft(body="", **notes)
    profile = (await save_as(service.PlatformAuthor(), service.create, group.id, "server_profile", values)).entry
    await write(world, "Disk full")

    assert await world.loop.run_pass() == 1
    assert titles(world.stub) == ["Disk full"]
    assert await passages(profile) == []
    assert await state() == (None, None, None)

    await save_as(world.person, service.change, profile.id, draft(body="It runs the shop.", **notes), 1)
    assert await world.loop.run_pass() == 1
    assert sent(world.stub) == [["About web-01\n\nIt runs the shop."]]
    assert [row.version for row in await passages(profile)] == [2]
