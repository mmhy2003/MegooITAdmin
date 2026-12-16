"""Relay usage: the tokens a model call used, read from the provider's answer as it passes through the relay.

The relay reads three API families: Anthropic Messages (`/messages`), OpenAI Chat Completions (`/chat/completions`)
and OpenAI Responses (`/responses`). A request of a family without a reader is not counted, so while a profile has a
token budget the relay refuses it. Pure: no I/O and no database; the forwarder feeds the bytes and writes the count.
"""

import json
from typing import Any

ANTHROPIC_MESSAGES, OPENAI_CHAT, OPENAI_RESPONSES = "anthropic_messages", "openai_chat", "openai_responses"
COUNT_TOKENS = "/messages/count_tokens"
WHOLE_LIMIT = 16 * 1024 * 1024  # a non-streamed answer is parsed whole up to this size

_ENDINGS = (("/messages", ANTHROPIC_MESSAGES), ("/chat/completions", OPENAI_CHAT), ("/responses", OPENAI_RESPONSES))
_ANTHROPIC_INPUT = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
# A Responses stream ends with one of these, and each carries the response's usage.
_RESPONSES_ENDINGS = ("response.completed", "response.incomplete", "response.failed")


def family_of(method: str, path: str) -> str | None:
    """POST to a path ending (trailing "/" stripped) with /messages, /chat/completions or /responses; else None.
    /messages/count_tokens is None."""
    if method.upper() != "POST":
        return None
    path = path.rstrip("/")
    for ending, family in _ENDINGS:
        if path.endswith(ending):
            return family
    return None


def passes_uncounted(method: str, path: str) -> bool:
    """GET and HEAD, and a POST to …/messages/count_tokens: they generate nothing."""
    method = method.upper()
    return method in ("GET", "HEAD") or (method == "POST" and path.rstrip("/").endswith(COUNT_TOKENS))


def with_usage_option(family: str | None, body: bytes) -> bytes:
    """For OPENAI_CHAT, a JSON object body with "stream": true whose stream_options.include_usage is not true gets
    stream_options.include_usage = true (other stream_options keys kept). Anything else, or a body that is not a JSON
    object, comes back unchanged (the same bytes object)."""
    if family != OPENAI_CHAT:
        return body
    try:
        request = json.loads(body)
    except ValueError:
        return body
    if not isinstance(request, dict) or request.get("stream") is not True:
        return body
    options = request.get("stream_options")
    if not isinstance(options, dict):
        options = {}
    if options.get("include_usage") is True:
        return body
    request["stream_options"] = {**options, "include_usage": True}
    return json.dumps(request).encode()


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class UsageReader:
    """Fed the answer's bytes as they pass; gives the tokens read so far. `streamed` when the answer's content type is
    text/event-stream: SSE `data:` lines are parsed one by one (a line may span chunks); otherwise the body is
    buffered up to WHOLE_LIMIT and parsed in finish(). A streamed line longer than WHOLE_LIMIT is dropped."""

    def __init__(self, family: str, streamed: bool):
        self.family = family
        self.streamed = streamed
        self.input_tokens = 0
        self.output_tokens = 0
        self.seen = False  # any usage was read
        self.complete = False  # the stream's terminal event was seen (message_stop, [DONE], a Responses ending)
        self._pending = bytearray()  # a streamed line not ended yet, or the whole answer so far
        self._over = False  # the whole answer, or the streamed line being read, passed WHOLE_LIMIT: it is not parsed

    def feed(self, chunk: bytes) -> None:
        if not self.streamed:
            if self._over:
                return
            if len(self._pending) + len(chunk) > WHOLE_LIMIT:
                self._over = True
                self._pending = bytearray()
                return
            self._pending += chunk
            return
        if self._over:
            start = chunk.find(b"\n")
            if start < 0:
                return
            self._over = False
            chunk = chunk[start + 1 :]
        self._pending += chunk
        end = self._pending.rfind(b"\n")
        if end < 0:
            if len(self._pending) > WHOLE_LIMIT:
                self._over = True
                self._pending = bytearray()
            return
        lines = bytes(self._pending[:end])
        del self._pending[: end + 1]
        for line in lines.split(b"\n"):
            self._line(line)

    def finish(self) -> None:
        rest = bytes(self._pending)
        self._pending = bytearray()
        if self.streamed:
            if not self._over:
                self._line(rest)
        elif not self._over:
            self._whole(rest)

    def _line(self, line: bytes) -> None:
        line = line.rstrip(b"\r")
        if not line.startswith(b"data:"):
            return
        data = line[5:].strip()
        if data == b"[DONE]":
            if self.family == OPENAI_CHAT:
                self.complete = True
            return
        try:
            event = json.loads(data)
        except ValueError:
            return
        if isinstance(event, dict):
            self._event(event)

    def _event(self, event: dict) -> None:
        if self.family == ANTHROPIC_MESSAGES:
            kind = event.get("type")
            if kind == "message_start":
                message = event.get("message")
                if isinstance(message, dict):
                    self._anthropic(message.get("usage"), start=True)
            elif kind == "message_delta":
                self._anthropic(event.get("usage"), start=False)
            elif kind == "message_stop":
                self.complete = True
        elif self.family == OPENAI_CHAT:
            self._openai(event.get("usage"), "prompt_tokens", "completion_tokens")
        elif self.family == OPENAI_RESPONSES and event.get("type") in _RESPONSES_ENDINGS:
            response = event.get("response")
            if isinstance(response, dict):
                self._openai(response.get("usage"), "input_tokens", "output_tokens")
            self.complete = True

    def _anthropic(self, usage: Any, start: bool) -> None:
        if not isinstance(usage, dict):
            return
        if start or any(usage.get(field) is not None for field in _ANTHROPIC_INPUT):
            self.input_tokens = sum(_count(usage.get(field)) for field in _ANTHROPIC_INPUT)
        output = usage.get("output_tokens")
        if isinstance(output, int) and not isinstance(output, bool):
            self.output_tokens = output
        self.seen = True

    def _openai(self, usage: Any, input_field: str, output_field: str) -> None:
        if not isinstance(usage, dict):
            return
        self.input_tokens = _count(usage.get(input_field))
        self.output_tokens = _count(usage.get(output_field))
        self.seen = True

    def _whole(self, body: bytes) -> None:
        try:
            answer = json.loads(body)
        except ValueError:
            return
        if not isinstance(answer, dict):
            return
        if self.family == ANTHROPIC_MESSAGES:
            self._anthropic(answer.get("usage"), start=True)
        elif self.family == OPENAI_CHAT:
            self._openai(answer.get("usage"), "prompt_tokens", "completion_tokens")
        elif self.family == OPENAI_RESPONSES:
            self._openai(answer.get("usage"), "input_tokens", "output_tokens")
