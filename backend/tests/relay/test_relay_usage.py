"""The relay's usage readers: which API family a request is, and the tokens its answer reports."""

import json
import tracemalloc

import pytest

from app.relay import usage
from app.relay.usage import ANTHROPIC_MESSAGES, OPENAI_CHAT, OPENAI_RESPONSES, UsageReader


@pytest.mark.parametrize(
    ("method", "path", "family"),
    [
        ("POST", "/v1/messages", ANTHROPIC_MESSAGES),
        ("POST", "/v1/chat/completions/", OPENAI_CHAT),
        ("POST", "/v1/responses", OPENAI_RESPONSES),
        ("POST", "/v1/messages/count_tokens", None),
        ("GET", "/v1/messages", None),
        ("POST", "/v1beta/models/x:generateContent", None),
    ],
)
def test_the_family_of_a_request(method, path, family):
    assert usage.family_of(method, path) == family


@pytest.mark.parametrize(
    ("method", "path", "passes"),
    [
        ("GET", "/v1/models", True),
        ("HEAD", "/anything/at/all", True),
        ("POST", "/v1/messages/count_tokens", True),
        ("POST", "/v1/embeddings", False),
    ],
)
def test_requests_that_generate_nothing_pass_uncounted(method, path, passes):
    assert usage.passes_uncounted(method, path) is passes


def test_a_streaming_chat_body_asks_for_its_usage():
    body = json.dumps({"model": "m", "stream": True, "stream_options": {"other": 1}}).encode()
    changed = json.loads(usage.with_usage_option(OPENAI_CHAT, body))
    assert changed == {"model": "m", "stream": True, "stream_options": {"other": 1, "include_usage": True}}


def test_a_streaming_chat_body_without_stream_options_gains_them():
    body = json.dumps({"model": "m", "stream": True}).encode()
    assert json.loads(usage.with_usage_option(OPENAI_CHAT, body))["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize(
    ("family", "body"),
    [
        (OPENAI_CHAT, json.dumps({"stream": True, "stream_options": {"include_usage": True}}).encode()),
        (OPENAI_CHAT, json.dumps({"stream": False}).encode()),
        (OPENAI_CHAT, json.dumps({"model": "m"}).encode()),
        (ANTHROPIC_MESSAGES, json.dumps({"stream": True}).encode()),
        (OPENAI_RESPONSES, json.dumps({"stream": True}).encode()),
        (None, json.dumps({"stream": True}).encode()),
        (OPENAI_CHAT, b"not json"),
        (OPENAI_CHAT, b"[1, 2]"),
    ],
)
def test_other_bodies_come_back_unchanged(family, body):
    assert usage.with_usage_option(family, body) is body


def _sse(*events):
    """Server-sent events: each item is (event name or None, data as a dict or a raw string)."""
    out = b""
    for name, data in events:
        if name is not None:
            out += f"event: {name}\n".encode()
        text = data if isinstance(data, str) else json.dumps(data)
        out += f"data: {text}\n\n".encode()
    return out


ANTHROPIC_START = (
    "message_start",
    {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "usage": {
                "input_tokens": 5,
                "cache_creation_input_tokens": 2,
                "cache_read_input_tokens": 3,
                "output_tokens": 1,
            },
        },
    },
)
ANTHROPIC_STREAM = _sse(
    ANTHROPIC_START,
    ("content_block_delta", {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}),
    ("message_delta", {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 4}}),
    ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}}),
    ("message_stop", {"type": "message_stop"}),
)


def _read(family, streamed, body, piece=None):
    reader = UsageReader(family, streamed)
    if piece is None:
        reader.feed(body)
    else:
        for at in range(0, len(body), piece):
            reader.feed(body[at : at + piece])
    reader.finish()
    return reader


def test_an_anthropic_stream_is_read_to_its_end():
    reader = _read(ANTHROPIC_MESSAGES, True, ANTHROPIC_STREAM)
    assert (reader.input_tokens, reader.output_tokens) == (10, 9)
    assert reader.seen and reader.complete


def test_an_anthropic_stream_in_small_pieces_reads_the_same():
    reader = _read(ANTHROPIC_MESSAGES, True, ANTHROPIC_STREAM, piece=3)
    assert (reader.input_tokens, reader.output_tokens) == (10, 9)
    assert reader.seen and reader.complete


def test_an_anthropic_message_delta_with_input_fields_replaces_the_input():
    body = _sse(
        ANTHROPIC_START,
        ("message_delta", {"type": "message_delta", "usage": {"input_tokens": 7, "output_tokens": 2}}),
    )
    reader = _read(ANTHROPIC_MESSAGES, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (7, 2)


@pytest.mark.parametrize("usage_field", [{}, {"output_tokens": None}, {"output_tokens": "many"}])
def test_an_anthropic_message_delta_without_an_output_count_keeps_the_output(usage_field):
    body = _sse(
        ANTHROPIC_START,
        ("message_delta", {"type": "message_delta", "usage": {"output_tokens": 4}}),
        ("message_delta", {"type": "message_delta", "usage": usage_field}),
    )
    reader = _read(ANTHROPIC_MESSAGES, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (10, 4)


def test_a_whole_anthropic_answer_is_read_in_finish():
    body = json.dumps(
        {"id": "msg_1", "usage": {"input_tokens": 5, "cache_read_input_tokens": 3, "output_tokens": 6}}
    ).encode()
    reader = UsageReader(ANTHROPIC_MESSAGES, False)
    reader.feed(body[:10])
    reader.feed(body[10:])
    assert not reader.seen
    reader.finish()
    assert (reader.input_tokens, reader.output_tokens) == (8, 6)
    assert reader.seen


def test_an_openai_chat_stream_with_a_usage_chunk():
    body = _sse(
        (None, {"choices": [{"delta": {"content": "hi"}}], "usage": None}),
        (None, {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}}),
        (None, "[DONE]"),
    )
    reader = _read(OPENAI_CHAT, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (11, 4)
    assert reader.seen and reader.complete


def test_an_openai_chat_stream_without_a_usage_chunk_reads_nothing():
    body = _sse((None, {"choices": [{"delta": {"content": "hi"}}]}), (None, "[DONE]"))
    reader = _read(OPENAI_CHAT, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (0, 0)
    assert not reader.seen
    assert reader.complete


def test_a_whole_openai_chat_answer():
    body = json.dumps({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 3}}).encode()
    reader = _read(OPENAI_CHAT, False, body)
    assert (reader.input_tokens, reader.output_tokens) == (12, 3)
    assert reader.seen


def test_a_responses_stream_is_read_at_response_completed():
    body = _sse(
        ("response.created", {"type": "response.created", "response": {"id": "r1", "usage": None}}),
        (
            "response.completed",
            {"type": "response.completed", "response": {"id": "r1", "usage": {"input_tokens": 20, "output_tokens": 8}}},
        ),
    )
    reader = _read(OPENAI_RESPONSES, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (20, 8)
    assert reader.seen and reader.complete


@pytest.mark.parametrize("ending", ["response.incomplete", "response.failed"])
def test_a_responses_stream_that_ends_short_is_still_read(ending):
    body = _sse(
        ("response.created", {"type": "response.created", "response": {"id": "r1", "usage": None}}),
        (ending, {"type": ending, "response": {"id": "r1", "usage": {"input_tokens": 20, "output_tokens": 3}}}),
    )
    reader = _read(OPENAI_RESPONSES, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (20, 3)
    assert reader.seen and reader.complete


def test_a_whole_responses_answer():
    body = json.dumps({"id": "r1", "usage": {"input_tokens": 21, "output_tokens": 9, "total_tokens": 30}}).encode()
    reader = _read(OPENAI_RESPONSES, False, body)
    assert (reader.input_tokens, reader.output_tokens) == (21, 9)
    assert reader.seen


def test_a_broken_off_stream_gives_the_totals_so_far():
    body = _sse(ANTHROPIC_START, ("message_delta", {"type": "message_delta", "usage": {"output_tokens": 4}}))
    reader = _read(ANTHROPIC_MESSAGES, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (10, 4)
    assert reader.seen
    assert not reader.complete


def test_a_last_line_without_a_newline_is_read_in_finish():
    body = b'data: {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 1}}'
    reader = UsageReader(OPENAI_CHAT, True)
    reader.feed(body)
    assert not reader.seen
    reader.finish()
    assert (reader.input_tokens, reader.output_tokens) == (2, 1)


def test_a_malformed_data_line_is_skipped():
    body = (
        _sse(ANTHROPIC_START)
        + b"data: {not json\r\n\r\n"
        + b"data: [1, 2]\n\n"
        + b'data: {"type": "message_delta", "usage": {"output_tokens": "many"}}\n\n'
        + _sse(("message_delta", {"type": "message_delta", "usage": {"output_tokens": 6}}))
        + _sse(("message_stop", {"type": "message_stop"}))
    )
    reader = _read(ANTHROPIC_MESSAGES, True, body)
    assert (reader.input_tokens, reader.output_tokens) == (10, 6)
    assert reader.complete


def test_a_malformed_whole_answer_reads_nothing():
    reader = _read(OPENAI_CHAT, False, b"<html>bad gateway</html>")
    assert not reader.seen
    assert (reader.input_tokens, reader.output_tokens) == (0, 0)


def test_a_whole_answer_over_the_limit_is_not_parsed():
    head = b'{"usage": {"prompt_tokens": 1, "completion_tokens": 1}, "pad": "'
    piece = b"x" * (1024 * 1024)
    pieces = usage.WHOLE_LIMIT // len(piece) * 2
    reader = UsageReader(OPENAI_CHAT, False)
    tracemalloc.start()
    try:
        reader.feed(head)
        for _ in range(pieces):
            reader.feed(piece)
        reader.feed(b'"}')
        reader.finish()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert not reader.seen
    assert peak < usage.WHOLE_LIMIT * 1.5


def test_a_streamed_line_over_the_limit_is_dropped():
    piece = b"x" * (1024 * 1024)
    pieces = usage.WHOLE_LIMIT // len(piece) * 2
    reader = UsageReader(OPENAI_CHAT, True)
    tracemalloc.start()
    try:
        reader.feed(b'data: {"usage": {"prompt_tokens": 1, "completion_tokens": 1}, "pad": "')
        for _ in range(pieces):
            reader.feed(piece)
        reader.feed(b'"}\n\ndata: {"usage": {"prompt_tokens": 7, "completion_tokens": 2}}\n\ndata: [DONE]\n\n')
        reader.finish()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < usage.WHOLE_LIMIT * 1.5
    assert (reader.input_tokens, reader.output_tokens) == (7, 2)
    assert reader.complete
