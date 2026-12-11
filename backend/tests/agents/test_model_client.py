"""The agents' model client on the wire: the real litellm package asks the local model stub. One chat completion with
the messages and the tools, the key as a bearer; the answer's text, tool calls, usage and cost; each way of failing is
a reason, and nothing reaches the log."""

import logging
import socket
from uuid import uuid4

import pytest
from model_stub import ModelStub

from app.agents.model_client import REASONS, ModelAnswer, ModelFailed, ToolCallAsked, complete

MODEL = "openai/megoo-stub"  # LiteLLM has no price for it
PRICED_MODEL = "openai/gpt-4o-mini"
KEY = "k" * 20
TIMEOUT = 1.5
MESSAGES = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Which servers are there?"}]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_servers",
            "description": "List the servers.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


async def failed_reason(stub: ModelStub, key: str | None = KEY, messages=MESSAGES, **kwargs) -> str:
    with pytest.raises(ModelFailed) as raised:
        await complete(MODEL, stub.url, key, messages, TOOLS, kwargs.pop("timeout", TIMEOUT), **kwargs)
    return raised.value.reason


async def test_a_text_reply_with_its_usage_and_no_price():
    async with ModelStub() as stub:
        stub.script = [{"text": "Two servers."}]
        answer = await complete(MODEL, stub.url, KEY, MESSAGES, TOOLS, TIMEOUT)
    assert answer == ModelAnswer("Two servers.", (), 11, 7, None)
    assert len(stub.requests) == 1
    request = stub.requests[0]
    assert request["path"].endswith("/chat/completions"), request["path"]
    assert request["authorization"] == "Bearer " + KEY
    assert request["body"]["messages"] == MESSAGES
    assert request["body"]["tools"] == TOOLS


async def test_no_key_sends_no_key_of_ours():
    """A self-hosted model may take no key. LiteLLM's openai provider sends no request without one; hosted_vllm does,
    with its own stand-in for a key."""
    async with ModelStub() as stub:
        stub.script = [{"text": "Two servers."}]
        answer = await complete("hosted_vllm/megoo-stub", stub.url, None, MESSAGES, TOOLS, TIMEOUT)
    assert answer.text == "Two servers."
    assert stub.requests[0]["path"].endswith("/chat/completions")
    assert stub.requests[0]["authorization"] in (None, "Bearer fake-api-key")


async def test_a_tool_call():
    async with ModelStub() as stub:
        stub.script = [{"tool_calls": [{"name": "list_servers", "arguments": {}}]}]
        answer = await complete(MODEL, stub.url, KEY, MESSAGES, TOOLS, TIMEOUT)
    assert answer.text is None
    assert answer.tool_calls == (ToolCallAsked("call_1", "list_servers", {}),)


@pytest.mark.parametrize("arguments", ["not json", "[1, 2]", '"text"'])
async def test_arguments_that_are_not_a_json_object_are_none(arguments):
    async with ModelStub() as stub:
        stub.script = [{"tool_calls": [{"name": "list_servers", "arguments": arguments}]}]
        answer = await complete(MODEL, stub.url, KEY, MESSAGES, TOOLS, TIMEOUT)
    assert answer.tool_calls == (ToolCallAsked("call_1", "list_servers", None),)


async def test_a_priced_model_has_a_cost():
    async with ModelStub() as stub:
        stub.script = [{"text": "Two servers."}]
        answer = await complete(PRICED_MODEL, stub.url, KEY, MESSAGES, TOOLS, TIMEOUT)
    assert isinstance(answer.cost_microusd, int)
    assert answer.cost_microusd > 0


@pytest.mark.parametrize(("status", "reason"), [(401, "key_refused"), (404, "unknown_model")])
async def test_a_refused_request(status, reason):
    async with ModelStub() as stub:
        stub.status = status
        assert await failed_reason(stub, retries=0) == reason


async def test_a_server_error_is_a_provider_error_after_two_retries():
    async with ModelStub() as stub:
        stub.status = 500
        assert await failed_reason(stub) == "provider_error"
    assert len(stub.requests) == 3


async def test_a_server_error_is_asked_once_without_retries():
    async with ModelStub() as stub:
        stub.status = 500
        assert await failed_reason(stub, retries=0) == "provider_error"
    assert len(stub.requests) == 1


async def test_a_context_too_long():
    async with ModelStub() as stub:
        stub.script = [
            {
                "status": 400,
                "error": {
                    "message": "This model's maximum context length is 8192 tokens",
                    "code": "context_length_exceeded",
                },
            }
        ]
        assert await failed_reason(stub, retries=0) == "context_too_long"


async def test_a_slow_model_is_too_slow():
    async with ModelStub() as stub:
        stub.delay = 1.0
        assert await failed_reason(stub, timeout=0.3, retries=0) == "too_slow"


async def test_a_closed_port_is_unreachable():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(ModelFailed) as raised:
        await complete(MODEL, f"http://127.0.0.1:{port}", KEY, MESSAGES, TOOLS, TIMEOUT, retries=0)
    assert raised.value.reason == "unreachable"


def test_a_reason_must_be_known():
    assert all(ModelFailed(reason).reason == reason for reason in REASONS)
    with pytest.raises(ValueError):
        ModelFailed("nope")


async def test_nothing_of_the_key_or_the_messages_reaches_the_log(caplog):
    key = "canary-key-" + uuid4().hex
    text = "canary-text-" + uuid4().hex
    caplog.set_level(logging.DEBUG)
    async with ModelStub() as stub:
        stub.status = 401
        assert await failed_reason(stub, key=key, messages=[{"role": "user", "content": text}]) == "key_refused"
    for record in caplog.records:
        logged = record.getMessage() + repr(record.args) + str(record.exc_info)
        assert key not in logged
        assert text not in logged
