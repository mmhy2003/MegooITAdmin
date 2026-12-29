"""The gateway's embedding model, built from the Owner's settings: none while it is off or not set up, an Embedder with
its key otherwise. The key is opened again only when the Owner changed the row, not when the loop saved a failure; a
vault door that does not answer is a failure of the model, and the next call asks the door again."""

import pytest
from conftest import owner_session
from embedding_stub import EmbeddingStub, numbers
from sqlalchemy import text

from app.embedding.client import EmbeddingFailed
from app.gateway.embedding import Embedder, EmbeddingModels
from app.vault.door import OpeningNotFound, OpeningUndecryptable, VaultUnavailable
from app.vault.value import SecretValue

MODEL = "openai/embed-stub"
KEY = b"embedding-key-" + b"k" * 20
TEXTS = ["The disk is full", "The certificate expired"]


class EmbeddingKeyDoor:
    """A stand-in for door() that answers embedding_key() with `key` and counts the asks. It raises `raises` when one
    is given."""

    def __init__(self, raises: Exception | None = None) -> None:
        self.asks = 0
        self.key = KEY
        self.raises = raises

    async def embedding_key(self) -> SecretValue:
        self.asks += 1
        if self.raises is not None:
            raise self.raises
        return SecretValue(self.key)


async def as_owner(statement: str, **values):
    """Runs one statement on the embedding model's row as the owner, and gives its updated_at and generation."""
    async with owner_session() as session:
        row = (await session.execute(text(f"{statement} RETURNING updated_at, generation"), values)).one()
        await session.commit()
        return row


async def set_model(enabled: bool, model: str | None, api_base: str | None = None):
    return await as_owner(
        "UPDATE embedding_model SET enabled = :enabled, model = :model, api_base = :api_base,"
        " generation = generation + 1, updated_at = now()",
        enabled=enabled,
        model=model,
        api_base=api_base,
    )


def models(gateway_sessions, door: EmbeddingKeyDoor) -> EmbeddingModels:
    return EmbeddingModels(gateway_sessions, vault=lambda: door)


async def test_off_gives_no_model(clean_embedding_model, gateway_sessions):
    await set_model(False, MODEL)
    door = EmbeddingKeyDoor()
    assert await models(gateway_sessions, door).model_now() is None
    assert door.asks == 0


async def test_not_set_up_gives_no_model(clean_embedding_model, gateway_sessions):
    door = EmbeddingKeyDoor()
    assert await models(gateway_sessions, door).model_now() is None
    assert door.asks == 0


async def test_on_gives_an_embedder_with_the_settings_and_the_key(clean_embedding_model, gateway_sessions):
    row = await set_model(True, MODEL, "http://embedding-stub:8092")
    model = await models(gateway_sessions, EmbeddingKeyDoor()).model_now()
    assert isinstance(model, Embedder)
    assert (model.name, model.api_base) == (MODEL, "http://embedding-stub:8092")
    assert (model.generation, model.updated_at) == (2, row.updated_at)
    assert model.key is not None and model.key.reveal() == KEY
    assert KEY.decode() not in repr(model)


async def test_the_key_is_opened_again_only_when_the_owner_changed_the_row(clean_embedding_model, gateway_sessions):
    await set_model(True, MODEL)
    door = EmbeddingKeyDoor()
    gateway = models(gateway_sessions, door)
    first = await gateway.model_now()
    second = await gateway.model_now()
    assert door.asks == 1
    assert second.key.reveal() == first.key.reveal() == KEY

    door.key = b"another-key"
    await as_owner("UPDATE embedding_model SET updated_at = now()")
    assert (await gateway.model_now()).key.reveal() == b"another-key"
    assert door.asks == 2


async def test_a_failure_the_loop_saves_does_not_open_the_key_again(clean_embedding_model, gateway_sessions):
    await set_model(True, MODEL)
    door = EmbeddingKeyDoor()
    gateway = models(gateway_sessions, door)
    first = await gateway.model_now()

    # As the gateway's role, which writes the state of its loop.
    async with gateway_sessions() as session:
        await session.execute(
            text("UPDATE embedding_model SET last_failure = 'too_slow', last_failure_at = now(), retry_at = now()")
        )
        await session.commit()

    assert (await gateway.model_now()).updated_at == first.updated_at
    assert door.asks == 1


async def test_no_key_saved_gives_a_model_without_a_key(clean_embedding_model, gateway_sessions):
    await set_model(True, "hosted_vllm/embed-stub", "http://embed.internal:8000")
    door = EmbeddingKeyDoor(OpeningNotFound("embedding-key: not found"))
    gateway = models(gateway_sessions, door)
    model = await gateway.model_now()
    assert isinstance(model, Embedder)
    assert model.key is None
    await gateway.model_now()
    assert door.asks == 1


@pytest.mark.parametrize(
    "raises",
    [
        VaultUnavailable("the vault door did not answer for embedding-key"),
        OpeningUndecryptable("embedding-key: undecryptable"),
    ],
    ids=["no answer", "undecryptable"],
)
async def test_a_key_the_vault_door_does_not_give_fails_and_is_asked_for_again(
    clean_embedding_model, gateway_sessions, raises
):
    await set_model(True, MODEL)
    door = EmbeddingKeyDoor(raises)
    gateway = models(gateway_sessions, door)

    with pytest.raises(EmbeddingFailed) as raised:
        await gateway.model_now()
    assert raised.value.reason == "vault_unavailable"

    door.raises = None
    assert (await gateway.model_now()).key.reveal() == KEY
    assert door.asks == 2


async def test_embed_gives_the_numbers_and_sends_the_key(clean_embedding_model, gateway_sessions):
    async with EmbeddingStub() as stub:
        await set_model(True, MODEL, stub.url)
        model = await models(gateway_sessions, EmbeddingKeyDoor()).model_now()
        vectors = await model.embed(TEXTS, 5.0)
    assert vectors == [pytest.approx(numbers(text)) for text in TEXTS]
    [request] = stub.requests
    assert request["authorization"] == "Bearer " + KEY.decode()
    assert (request["body"]["model"], request["body"]["input"]) == ("embed-stub", TEXTS)


async def test_embed_waits_no_longer_than_the_timeout(clean_embedding_model, gateway_sessions):
    async with EmbeddingStub() as stub:
        stub.delay = 1.5
        await set_model(True, MODEL, stub.url)
        model = await models(gateway_sessions, EmbeddingKeyDoor()).model_now()
        with pytest.raises(EmbeddingFailed) as raised:
            await model.embed(TEXTS, 0.3)
    assert raised.value.reason == "too_slow"
