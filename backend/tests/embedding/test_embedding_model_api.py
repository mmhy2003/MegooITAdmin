"""The Owner's routes of the embedding model: its settings and sealed key, how many entries are ready, the state the
gateway's loop left, and the Test."""

from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import add_grant, events, make_group, make_server, signed_in
from embedding_stub import DIMENSIONS, EmbeddingStub
from kb_helpers import draft, person_author, save_as
from sqlalchemy import select, update
from vault_door_helpers import forget_master_key, open_column, refusing_door

from app.audit.catalog import category_of
from app.embedding.client import EmbeddingFailed
from app.embedding.models import EmbeddingModelSettings
from app.embedding.service import SAMPLE_TEXT
from app.kb import service as kb_service
from app.kb.models import KbPassage
from app.vault.crypto import is_sealed_blob
from app.vault.door import use_door
from app.vault.sealing import EMBEDDING_MODEL_ROW
from conftest import owner_session

pytestmark = pytest.mark.usefixtures("clean_embedding_model")

URL = "/api/embedding-model"
KEY = "sk-embedding-key-0123456789"
MODEL = "openai/embed-stub"
SETTINGS = {"enabled": True, "model": MODEL, "api_base": None, "api_key": KEY}


async def saved() -> EmbeddingModelSettings:
    async with owner_session() as session:
        return await session.scalar(select(EmbeddingModelSettings).where(EmbeddingModelSettings.id == 1))


async def saved_key() -> str | None:
    row = await saved()
    return None if row.api_key is None else open_column("embedding-key", EMBEDDING_MODEL_ROW, row.api_key).decode()


async def set_columns(**values) -> None:
    """Sets columns of the settings row as the owner, as the gateway's loop does with its state."""
    async with owner_session() as session:
        await session.execute(update(EmbeddingModelSettings).values(**values))
        await session.commit()


async def add_passage(entry_id, *, version: int, generation: int, number: int = 0) -> None:
    async with owner_session() as session:
        session.add(
            KbPassage(
                entry_id=entry_id,
                number=number,
                version=version,
                generation=generation,
                start_at=0,
                end_at=4,
                embedding=[1.0, 0.0],
            )
        )
        await session.commit()


async def test_get_before_setup_shows_no_model_no_key_and_nothing_ready(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.get(URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body.pop("updated_at") is not None
    assert body == {
        "enabled": False,
        "model": None,
        "api_base": None,
        "key_set": False,
        "key_changed_at": None,
        "ready": 0,
        "total": 0,
        "last_failure": None,
        "last_failure_at": None,
        "retry_at": None,
    }


async def test_put_keeps_replaces_or_removes_the_key(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        first = await client.put(URL, json=SETTINGS)
        first_changed_at = (await saved()).key_changed_at
        omitted = {key: value for key, value in SETTINGS.items() if key != "api_key"}
        kept = await client.put(URL, json=omitted | {"enabled": False})
        kept_key, kept_changed_at = await saved_key(), (await saved()).key_changed_at
        replaced = await client.put(URL, json=SETTINGS | {"api_key": "sk-new-one"})
        replaced_key = await saved_key()
        got = await client.get(URL)
        removed = await client.put(URL, json=SETTINGS | {"api_key": ""})

    assert first.status_code == 200, first.text
    assert first.json()["key_set"] is True and first_changed_at is not None
    assert (kept.json()["key_set"], kept.json()["enabled"], kept_key) == (True, False, KEY)
    assert kept_changed_at == first_changed_at
    assert replaced_key == "sk-new-one"
    assert got.json() == replaced.json()
    assert (removed.json()["key_set"], removed.json()["key_changed_at"]) == (False, None)
    row = await saved()
    assert (row.api_key, row.key_changed_at) == (None, None)
    for response in (first, kept, replaced, got, removed):
        assert KEY not in response.text and "sk-new-one" not in response.text


async def test_the_key_is_saved_as_a_sealed_blob(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.put(URL, json=SETTINGS)

    assert response.status_code == 200, response.text
    row = await saved()
    assert is_sealed_blob(row.api_key) and KEY.encode() not in row.api_key
    assert open_column("embedding-key", EMBEDDING_MODEL_ROW, row.api_key) == KEY.encode()
    assert (row.enabled, row.model, row.api_base) == (True, MODEL, None)


async def test_a_key_without_a_master_key_is_503_vault_not_ready(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await forget_master_key()
        response = await client.put(URL, json=SETTINGS)

    assert (response.status_code, response.json()) == (503, {"detail": "vault_not_ready"})
    row = await saved()
    assert (row.model, row.generation) == (None, 1)
    assert await events("embedding_model.changed") == []


async def test_put_checks_the_model_and_the_api_base(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        ftp = await client.put(URL, json=SETTINGS | {"api_base": "ftp://x"})
        blank_model = await client.put(URL, json=SETTINGS | {"model": "  "})
        long_model = await client.put(URL, json=SETTINGS | {"model": "m" * 201})
        long_key = await client.put(URL, json=SETTINGS | {"api_key": "k" * 4097})
        blank_base = await client.put(URL, json=SETTINGS | {"model": " embed ", "api_base": "  "})

    assert [r.status_code for r in (ftp, blank_model, long_model, long_key)] == [422] * 4
    assert blank_base.status_code == 200, blank_base.text
    assert (blank_base.json()["model"], blank_base.json()["api_base"]) == ("embed", None)
    assert len(await events("embedding_model.changed")) == 1


async def test_the_generation_goes_up_only_with_the_model_or_the_api_base(api, clock):
    based = SETTINGS | {"api_base": "https://models.example.com/v1"}
    generations = [(await saved()).generation]
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        for body in (
            SETTINGS,  # the model is new
            SETTINGS | {"api_key": "sk-new-one"},  # only the key
            SETTINGS | {"enabled": False},  # the key again, and the switch
            SETTINGS | {"api_key": None},  # only the switch
            based,  # the API base
            based | {"model": "openai/other"},  # the model
            based | {"model": "openai/other"},  # nothing
        ):
            response = await client.put(URL, json=body)
            assert response.status_code == 200, response.text
            generations.append((await saved()).generation)

    assert generations == [1, 2, 2, 2, 2, 3, 4, 4]


async def test_get_shows_the_loops_state_and_put_clears_it(api, clock):
    failed_at = datetime.now(UTC).replace(microsecond=0)
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(URL, json=SETTINGS)
        await set_columns(
            last_failure="unreachable", last_failure_at=failed_at, retry_at=failed_at + timedelta(seconds=30)
        )
        shown = (await client.get(URL)).json()
        put = (await client.put(URL, json=SETTINGS | {"api_key": None})).json()

    assert shown["last_failure"] == "unreachable"
    assert datetime.fromisoformat(shown["last_failure_at"]) == failed_at
    assert datetime.fromisoformat(shown["retry_at"]) == failed_at + timedelta(seconds=30)
    assert (put["last_failure"], put["last_failure_at"], put["retry_at"]) == (None, None, None)
    row = await saved()
    assert (row.last_failure, row.last_failure_at, row.retry_at) == (None, None, None)


async def test_an_entry_is_ready_with_passages_of_its_current_version_and_generation(api, clock):
    group = await make_group("staging")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        author = await person_author(owner)
        first = (await save_as(author, kb_service.create, group.id, "runbook", draft())).entry
        second = (await save_as(author, kb_service.create, None, "runbook", draft(title="Another"))).entry
        await save_as(author, kb_service.change, second.id, draft(title="Another", body="Port 81 was taken."), 1)
        await client.put(URL, json=SETTINGS)
        generation = (await saved()).generation

        async def counts() -> tuple[int, int]:
            body = (await client.get(URL)).json()
            return body["ready"], body["total"]

        none = await counts()
        await add_passage(second.id, version=1, generation=generation)
        older_version = await counts()
        await add_passage(first.id, version=1, generation=generation - 1)
        older_generation = await counts()
        await add_passage(first.id, version=1, generation=generation, number=1)
        await add_passage(first.id, version=1, generation=generation, number=2)
        one = await counts()
        changed = (await client.put(URL, json=SETTINGS | {"model": "openai/other"})).json()

    assert (none, older_version, older_generation, one) == ((0, 2), (0, 2), (0, 2), (1, 2))
    assert (changed["ready"], changed["total"]) == (0, 2)


async def test_a_profile_with_empty_notes_is_not_counted(api, clock):
    group = await make_group("staging")
    server = await make_server(group.id, "web-01")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        author = await person_author(owner)
        entry = (await save_as(author, kb_service.create, group.id, "runbook", draft())).entry
        empty = draft(title="About web-01", body="", server_ids=[server.id])
        await save_as(kb_service.PlatformAuthor(), kb_service.create, group.id, "server_profile", empty)
        await add_passage(entry.id, version=1, generation=(await saved()).generation)
        body = (await client.get(URL)).json()

    assert (body["ready"], body["total"]) == (1, 1)


async def test_put_is_audited_with_the_change_and_what_happened_to_the_key(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        await client.put(URL, json=SETTINGS)
        based = SETTINGS | {"api_base": "https://models.example.com/v1"}
        await client.put(URL, json=based | {"api_key": None})
        await client.put(URL, json=based | {"api_key": "sk-new-one", "enabled": False})
        await client.put(URL, json=based | {"api_key": ""})

    first, second, third, fourth = await events("embedding_model.changed")
    assert (first.actor_id, first.result, first.target_type, first.target_id, first.target_name) == (
        str(owner.id),
        "success",
        "embedding_model",
        "1",
        "Embedding model",
    )
    assert first.change == {
        "enabled": {"before": False, "after": True},
        "model": {"before": None, "after": MODEL},
    }
    assert second.change == {"api_base": {"before": None, "after": "https://models.example.com/v1"}}
    assert third.change == {"enabled": {"before": True, "after": False}}
    assert fourth.change == {"enabled": {"before": False, "after": True}}
    assert [e.result_detail for e in (first, second, third, fourth)] == [
        {"key": "replaced"},
        {"key": "kept"},
        {"key": "replaced"},
        {"key": "removed"},
    ]
    for event in (first, second, third, fourth):
        assert KEY not in str(event.change) + str(event.result_detail)
        assert "sk-new-one" not in str(event.change) + str(event.result_detail)


def test_the_events_are_of_the_ai_agents_category():
    assert {category_of(f"embedding_model.{action}").key for action in ("changed", "tested")} == {"agents"}


async def test_testing_before_setup_is_409_embedding_model_not_set_up(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.post(f"{URL}/test")

    assert (response.status_code, response.json()) == (409, {"detail": "embedding_model_not_set_up"})
    assert await events("embedding_model.tested") == []


async def test_the_test_embeds_the_sample_with_the_saved_key_while_it_is_off(api, clock):
    async with EmbeddingStub() as stub:
        async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
            await client.put(URL, json=SETTINGS | {"enabled": False, "api_base": stub.url})
            response = await client.post(f"{URL}/test")

    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["ms"], int) and body["ms"] >= 0
    assert DIMENSIONS == 16
    assert body == {"ok": True, "ms": body["ms"], "dimensions": 16, "reason": None}
    assert [(r["body"]["input"], r["authorization"]) for r in stub.requests] == [([SAMPLE_TEXT], f"Bearer {KEY}")]
    (tested,) = await events("embedding_model.tested")
    assert (tested.actor_id, tested.result, tested.target_type) == (str(owner.id), "success", "embedding_model")
    assert tested.result_detail == {"ok": True, "reason": None, "ms": body["ms"], "dimensions": 16}


async def test_a_model_that_fails_is_a_failed_test(api, clock):
    async with EmbeddingStub() as stub:
        stub.status = 500
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            await client.put(URL, json=SETTINGS | {"api_base": stub.url})
            response = await client.post(f"{URL}/test")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {"ok": False, "ms": body["ms"], "dimensions": None, "reason": "provider_error"}
    (tested,) = await events("embedding_model.tested")
    assert tested.result == "failure"
    assert tested.result_detail == {"ok": False, "reason": "provider_error", "ms": body["ms"], "dimensions": None}


async def test_a_vault_door_that_is_down_is_vault_unavailable(api, clock):
    async with EmbeddingStub() as stub:
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            await client.put(URL, json=SETTINGS | {"api_base": stub.url})
            use_door(refusing_door())
            response = await client.post(f"{URL}/test")

    assert response.status_code == 200, response.text
    assert (response.json()["ok"], response.json()["reason"]) == (False, "vault_unavailable")
    assert stub.requests == []
    (tested,) = await events("embedding_model.tested")
    assert tested.result == "failure"


async def test_without_a_saved_key_the_model_is_asked_with_none(api, clock, monkeypatch):
    asked = []

    async def embed(*args):
        asked.append(args)
        raise EmbeddingFailed("unreachable")

    monkeypatch.setattr("app.embedding.service.client.embed", embed)
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await client.put(URL, json=SETTINGS | {"api_key": None, "api_base": "https://embed.example.com"})
        response = await client.post(f"{URL}/test")

    assert response.json()["reason"] == "unreachable"
    assert asked == [(MODEL, "https://embed.example.com", None, [SAMPLE_TEXT], 10.0)]


async def test_others_get_403(api, clock):
    group = await make_group("staging")
    async with (
        signed_in(api, clock, "ada@example.com") as (ada, admin_client),
        signed_in(api, clock, "otto@example.com") as (otto, operator_client),
        signed_in(api, clock, "aud@example.com", "auditor") as (_, auditor_client),
    ):
        await add_grant(ada.id, group.id, "admin")
        await add_grant(otto.id, group.id, "operator")
        answers = []
        for client in (admin_client, operator_client, auditor_client):
            answers += [
                await client.get(URL),
                await client.put(URL, json=SETTINGS),
                await client.post(f"{URL}/test"),
            ]

    assert [(r.status_code, r.json()) for r in answers] == [(403, {"detail": "forbidden"})] * 9
    assert (await saved()).model is None
    assert [e for action in ("changed", "tested") for e in await events(f"embedding_model.{action}")] == []
