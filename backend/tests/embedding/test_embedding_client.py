"""The client on the wire: the real litellm package asks a local stub. One request with the key as a bearer, one list of
numbers per text in the texts' order; each way of failing has its reason, and nothing reaches the log."""

import logging
import logging.config
import socket
from uuid import uuid4

import pytest
import uvicorn.config
from embedding_stub import EmbeddingStub, numbers

from app.embedding.client import MAX_DIMENSIONS, EmbeddingFailed, embed

MODEL = "openai/embed-stub"
KEY = "k" * 20
TIMEOUT = 5.0
TEXTS = ["The disk is full", "The certificate expired"]


def answer(*vectors: list[float]) -> dict:
    data = [{"object": "embedding", "index": n, "embedding": vector} for n, vector in enumerate(vectors)]
    return {"object": "list", "model": "embed-stub", "data": data, "usage": {"prompt_tokens": 1, "total_tokens": 1}}


async def failure(stub: EmbeddingStub, model: str = MODEL, key: str | None = KEY, timeout: float = TIMEOUT) -> str:
    with pytest.raises(EmbeddingFailed) as raised:
        await embed(model, stub.url, key, TEXTS, timeout)
    return raised.value.reason


async def test_one_post_with_the_key_the_texts_and_the_model():
    async with EmbeddingStub() as stub:
        vectors = await embed(MODEL, stub.url, KEY, TEXTS, TIMEOUT)
    assert len(stub.requests) == 1
    request = stub.requests[0]
    assert request["method"] == "POST"
    assert request["path"].endswith("/embeddings"), request["path"]
    assert request["authorization"] == "Bearer " + KEY
    assert request["body"]["input"] == TEXTS
    assert request["body"]["model"] == "embed-stub"
    assert request["body"]["encoding_format"] == "float"
    assert vectors == [pytest.approx(numbers(text)) for text in TEXTS]


async def test_an_answer_in_another_order_comes_back_in_the_order_of_the_texts():
    async with EmbeddingStub() as stub:
        stub.answer = answer(*(numbers(text) for text in TEXTS))
        stub.answer["data"].reverse()
        vectors = await embed(MODEL, stub.url, KEY, TEXTS, TIMEOUT)
    assert vectors == [pytest.approx(numbers(text)) for text in TEXTS]


async def test_a_self_hosted_model_takes_no_key(monkeypatch):
    """The request holds no real key, not even one of the process's environment."""
    monkeypatch.setenv("OPENAI_API_KEY", "key-of-the-environment")
    async with EmbeddingStub() as stub:
        vectors = await embed("hosted_vllm/embed-stub", stub.url, None, TEXTS, TIMEOUT)
    assert vectors == [pytest.approx(numbers(text)) for text in TEXTS]
    assert len(stub.requests) == 1
    assert "key-of-the-environment" not in repr(stub.requests)


@pytest.mark.parametrize("model", [MODEL, "hosted_vllm/embed-stub"])
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (400, "refused"),
        (401, "key_refused"),
        (403, "key_refused"),
        (404, "unknown_model"),
        (429, "rate_limited"),
        (500, "provider_error"),
        (503, "provider_error"),
    ],
)
async def test_a_failed_request_is_not_sent_again(model, status, reason):
    async with EmbeddingStub() as stub:
        stub.status = status
        assert await failure(stub, model) == reason
    assert len(stub.requests) == 1


async def test_a_text_the_model_refuses():
    async with EmbeddingStub() as stub:
        stub.refuse = "certificate"
        assert await failure(stub) == "refused"
    assert len(stub.requests) == 1


async def test_a_slow_answer_is_too_slow():
    async with EmbeddingStub() as stub:
        stub.delay = 1.5
        assert await failure(stub, timeout=0.5) == "too_slow"
    assert len(stub.requests) == 1


@pytest.mark.parametrize("model", [MODEL, "hosted_vllm/embed-stub"])
async def test_a_closed_port_is_unreachable(model):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(EmbeddingFailed) as raised:
        await embed(model, f"http://127.0.0.1:{port}", KEY, TEXTS, TIMEOUT)
    assert raised.value.reason == "unreachable"


@pytest.mark.parametrize(
    "vectors",
    [
        pytest.param([[1.0, 2.0]], id="one for two texts"),
        pytest.param([[1.0, 2.0], [1.0]], id="uneven lengths"),
        pytest.param([[1.0, 2.0], [0.0, 0.0]], id="only zeros"),
        pytest.param([[], []], id="empty lists"),
        pytest.param([], id="no embedding"),
        pytest.param([[1.0] * (MAX_DIMENSIONS + 1)] * 2, id="too many numbers"),
    ],
)
async def test_an_answer_out_of_shape(vectors):
    async with EmbeddingStub() as stub:
        stub.answer = answer(*vectors)
        assert await failure(stub) == "out_of_shape"
    assert len(stub.requests) == 1


async def test_the_most_numbers_a_column_stores_are_taken():
    assert MAX_DIMENSIONS == 16_000
    async with EmbeddingStub() as stub:
        stub.answer = answer(*[[1.0] * MAX_DIMENSIONS] * 2)
        vectors = await embed(MODEL, stub.url, KEY, TEXTS, TIMEOUT)
    assert [len(vector) for vector in vectors] == [MAX_DIMENSIONS] * 2


@pytest.mark.parametrize("status", [200, 500])
async def test_nothing_of_the_key_or_the_text_reaches_the_log(status, caplog, capsys):
    # The gateway's process builds a uvicorn.Config, whose logging config enables every existing logger again.
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    key, text = "canary-key-" + uuid4().hex, "canary-text-" + uuid4().hex
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="app")
    async with EmbeddingStub() as stub:
        stub.status = status
        if status == 200:
            await embed(MODEL, stub.url, key, [text], TIMEOUT)
        else:
            with pytest.raises(EmbeddingFailed):
                await embed(MODEL, stub.url, key, [text], TIMEOUT)
    captured = capsys.readouterr()
    records = [r.getMessage() + repr(r.args) + str(r.exc_info) for r in caplog.records]
    for seen in [*records, captured.out, captured.err]:
        assert key not in seen
        assert text not in seen
