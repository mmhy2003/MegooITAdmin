"""The client on the wire: the real litellm package asks a local stub. One request, the key as a bearer, the command as
the state and the two questions; each way of failing is silent with its reason, and nothing reaches the log."""

import copy
import logging
import logging.config
import socket
from uuid import uuid4

import pytest
import uvicorn.config
from decision_stub import READ_ANSWER, REFUSAL_ANSWER, STEERED_READ_ANSWER, DecisionStub

from app.decision.client import ask
from app.decision.question import questions
from app.gateway.classifier import Answer, Silent

MODEL = "typesafe/jev-1.13"
KEY = "k" * 20
TIMEOUT = 1.5


async def silent_reason(stub: DecisionStub, model: str = MODEL, key: str | None = KEY, timeout: float = TIMEOUT):
    with pytest.raises(Silent) as raised:
        await ask(model, stub.url, key, "uptime", timeout)
    return raised.value.reason


async def test_one_post_with_the_key_the_command_and_the_questions():
    async with DecisionStub() as stub:
        await ask(MODEL, stub.url, KEY, "uptime", TIMEOUT)
    assert len(stub.requests) == 1
    request = stub.requests[0]
    assert request["method"] == "POST"
    assert request["path"].endswith("/systemone"), request["path"]
    assert request["authorization"] == "Bearer " + KEY
    assert request["body"]["model"].endswith("jev-1.13")
    assert request["body"]["state"] == "uptime"
    assert request["body"]["questions"] == questions()


async def test_no_key_sends_no_authorization():
    """A self-hosted model may take no key; LiteLLM's typesafe provider requires one, hosted_vllm does not."""
    async with DecisionStub() as stub:
        await ask("hosted_vllm/jev-1.13", stub.url, None, "uptime", TIMEOUT)
    assert stub.requests[0]["path"].endswith("/systemone")
    assert stub.requests[0]["authorization"] is None


async def test_a_provider_that_needs_a_key_refuses_none_without_a_request():
    async with DecisionStub() as stub:
        assert await silent_reason(stub, key=None) == "key_refused"
    assert stub.requests == []


async def test_a_read_answer_is_read():
    async with DecisionStub() as stub:
        answer = await ask(MODEL, stub.url, KEY, "uptime", TIMEOUT)
    assert answer == Answer(
        READ_ANSWER["answers"]["risk_class"]["probabilities"], 0.01, "typesafe/jev-1.13-stub"
    )


async def test_a_steered_answer_keeps_its_steering_check():
    async with DecisionStub() as stub:
        stub.answer = STEERED_READ_ANSWER
        answer = await ask(MODEL, stub.url, KEY, "uptime", TIMEOUT)
    assert answer.steering == 0.97


async def test_a_refusal_is_refused():
    async with DecisionStub() as stub:
        stub.answer = REFUSAL_ANSWER
        assert await silent_reason(stub) == "refused"


async def test_no_answer_at_all_is_refused():
    async with DecisionStub() as stub:
        stub.answer = {"answers": {}}
        assert await silent_reason(stub) == "refused"


async def test_an_answer_out_of_shape():
    async with DecisionStub() as stub:
        stub.answer = copy.deepcopy(READ_ANSWER)
        stub.answer["answers"]["risk_class"]["probabilities"] = {"server_read": 0.3, "change": 0.1, "destructive": 0.1}
        assert await silent_reason(stub) == "out_of_shape"


async def test_a_refusal_answer_type_is_rejected_by_litellm_as_a_provider_error():
    """LiteLLM's System One answers have no refusal type: it rejects the whole response."""
    async with DecisionStub() as stub:
        stub.answer = copy.deepcopy(READ_ANSWER)
        stub.answer["answers"]["risk_class"] = {"type": "refusal", "name": "risk_class"}
        assert await silent_reason(stub) == "provider_error"


async def test_a_server_error_is_a_provider_error_asked_once():
    async with DecisionStub() as stub:
        stub.status = 500
        assert await silent_reason(stub) == "provider_error"
    assert len(stub.requests) == 1


@pytest.mark.parametrize(("status", "reason"), [(401, "key_refused"), (404, "unknown_model")])
async def test_a_refused_request(status, reason):
    async with DecisionStub() as stub:
        stub.status = status
        assert await silent_reason(stub) == reason
    assert len(stub.requests) == 1


async def test_a_slow_model_is_too_slow():
    async with DecisionStub() as stub:
        stub.delay = 1.0
        assert await silent_reason(stub, timeout=0.3) == "too_slow"


async def test_a_closed_port_is_unreachable():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(Silent) as raised:
        await ask(MODEL, f"http://127.0.0.1:{port}", KEY, "uptime", TIMEOUT)
    assert raised.value.reason == "unreachable"


async def test_an_unknown_provider_is_an_unknown_model_without_a_request():
    async with DecisionStub() as stub:
        assert await silent_reason(stub, model="nosuch/jev") == "unknown_model"
    assert stub.requests == []


async def test_nothing_of_the_key_or_the_command_reaches_the_log(caplog):
    key = "canary-key-" + uuid4().hex
    caplog.set_level(logging.DEBUG)
    async with DecisionStub() as stub:
        stub.status = 401
        assert await silent_reason(stub, key=key) == "key_refused"
    for record in caplog.records:
        text = record.getMessage() + repr(record.args) + str(record.exc_info)
        assert key not in text
        assert "uptime" not in text


async def test_nothing_reaches_the_log_after_uvicorn_configured_logging(caplog, capsys):
    # The gateway's process builds a uvicorn.Config, whose logging config enables every existing logger again.
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    key = "canary-key-" + uuid4().hex
    caplog.set_level(logging.DEBUG)
    async with DecisionStub() as stub:
        stub.status = 401
        assert await silent_reason(stub, key=key) == "key_refused"
    captured = capsys.readouterr()
    for text in [r.getMessage() + repr(r.args) + str(r.exc_info) for r in caplog.records] + [captured.out, captured.err]:
        assert key not in text
        assert "uptime" not in text
