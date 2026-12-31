"""A local stand-in for an agent's model provider: an HTTP server that records the POSTs it gets and answers them in
the three API families the relay counts, by the path's ending (its query and a trailing "/" stripped):
`…/chat/completions` with an OpenAI chat completion, `…/messages` with an Anthropic message, `…/responses` with an
OpenAI response, and `…/messages/count_tokens` with {"input_tokens": 11}; any other path is 404. Standard library
only, so the stack runs this file as a script in a plain Python image, with `incident.py` beside it:
`python model_stub.py` serves `served` on 0.0.0.0:8091 (the write-up policy of `incident.py` when the platform asks
for a resolution, its incident policy when a person's text carries alert evidence, the knowledge base's tour when it
holds "knowledge base: <query> | <query> | <group>", the tour otherwise), and `GET /received` tells what it has
received.

A reply is {"text": str} and/or {"tool_calls": [{"name", "arguments"}]}, with an optional
"usage": {"prompt_tokens", "completion_tokens"} (11 and 7 by default; Anthropic and Responses answers give them as
input and output tokens), or {"status": int, "error": {...}}. A request without tools (a title, a summary, an agent's
side call) gets {"text": "megoo stub"}. Otherwise the replies of `script` are served in order; once it is empty,
`policy` answers (the tour unless a test sets another). The tour takes a `Seen`, the family's request made neutral; a
policy set by a test gets a chat request's messages, and a `Seen` in the other families. The tour lists the servers,
proposes `uptime` on the first one, then says so; when a person's message says "twice", it proposes `uptime` twice
before it says so. It calls the offered tool whose name ends with the gateway's (`mcp__megooitadmin__list_servers`),
and knows a result's tool by the call it answers, or by its `<tool-data tool="…">` line. A Responses `namespace`
tool's functions are offered as "namespace.name", and called with the namespace apart, as Codex expects. The
knowledge base's tour searches for each query, reads the second search's first entry, writes a resolution in the
group, then says so.

A request with "stream": true gets its 200 answer as server-sent events. Chat: the role, the text's pieces, the tool
calls, the finish reason, the usage (when "stream_options" asks for it), then [DONE]; such a reply may also carry
"pieces": [str] (the text's pieces; by default it is split after each run of spaces), "piece_delay": float (seconds
slept before each piece) and "fail_after": int (after that many pieces, an error event, and the stream closes).
Anthropic: message_start (input tokens), each block's start, deltas and stop, message_delta (output tokens),
message_stop. Responses: response.created, response.in_progress, each item's events, response.completed with the
whole response."""

import asyncio
import json
import re
from dataclasses import dataclass, field

from incident import PLATFORM_ASKS, alert_of, asks_for_write_up, incident_policy, write_up_policy

USAGE = {"prompt_tokens": 11, "completion_tokens": 7}
COUNTED = {"input_tokens": 11}
NO_TOOLS = {"text": "megoo stub"}
TOOL_LINE = re.compile(r'<tool-data[^>\n]*\btool="([^"]*)"')
KB_ASK = re.compile(r"knowledge base:([^|\n]+)\|([^|\n]+)\|([^|\n]+)")
ENTRY_ID = re.compile(r'\\*"id\\*":\s*\\*"([0-9a-f-]{36})')  # also through JSON inside JSON strings
SEARCH_FIRST = "Before you propose anything, call kb_search"  # only app.agents.replay.ACP_RULES has it
PIECE = re.compile(r"\S+\s*|\s+")
NAMESPACE = "."  # between a Responses namespace tool's name and its function's: a function's name has no "."
STREAM_ERROR = {"error": {"message": "The stub failed mid-answer.", "type": "stub"}}
CHAT, ANTHROPIC, RESPONSES, COUNT_TOKENS = "chat", "anthropic", "responses", "count_tokens"
ENDINGS = (
    ("/messages/count_tokens", COUNT_TOKENS),
    ("/chat/completions", CHAT),
    ("/messages", ANTHROPIC),
    ("/responses", RESPONSES),
)


@dataclass
class Seen:
    """A request's view, whatever its family."""

    tools: list[str] = field(default_factory=list)  # the tool names the request offers
    results: list[tuple[str, str]] = field(default_factory=list)  # (tool name, result text), in order
    user_texts: list[str] = field(default_factory=list)
    search_first: bool = False  # the agent's rules say to search the knowledge base before anything else
    before_request: int = 0  # how many results came before the platform's request for a write-up

    def heard(self, text):
        """Adds a person's text; the platform's request comes as one."""
        self.user_texts.append(text)
        if PLATFORM_ASKS in text:
            self.before_request = len(self.results)


def _seen(body):
    """An empty view of the request, but for what its whole JSON says."""
    return Seen(search_first=SEARCH_FIRST in json.dumps(body))


def tour(seen):
    """The tour's reply to `seen` (or to a chat request's messages)."""
    if not isinstance(seen, Seen):
        seen = chat_seen({"messages": seen})
    if not seen.results:
        return {"tool_calls": [{"name": _offered(seen, "list_servers"), "arguments": {}}]}
    tools = [tool for tool, _ in seen.results]
    listed = next((text for tool, text in seen.results if tool.endswith("list_servers")), None)
    if tools[-1].endswith("list_servers"):
        return _uptime(seen, _first_server(seen.results[-1][1]))
    twice = any("twice" in text for text in seen.user_texts)
    ran = len([tool for tool in tools if tool.endswith("run_command")])
    if tools[-1].endswith("run_command") and twice and ran < 2 and listed is not None:
        return _uptime(seen, _first_server(listed))
    return {"text": "uptime ran."}


def kb_tour(seen, asked):
    """The knowledge base's tour, for `asked`: the two queries and the group of the new entry."""
    first, second, group = asked
    results = [(tool, text) for tool, text in seen.results if tool.endswith(("kb_search", "kb_read", "kb_write"))]
    if len(results) < 2:
        return _call(seen, "kb_search", {"query": second if results else first})
    tool, text = results[-1]
    if tool.endswith("kb_search"):
        found = ENTRY_ID.search(text)
        return _call(seen, "kb_read", {"entry_id": found and found.group(1)})
    if tool.endswith("kb_read"):
        body = "Followed the entry.\n\n```evidence\ndf -h: 40%\n```\n"
        return _call(
            seen, "kb_write", {"type": "resolution", "title": "Freed the storage", "body": body, "group": group}
        )
    return {"text": "The knowledge base helped."}


def kb_asked(seen):
    """The two queries and the group a person's text names after "knowledge base:", or None."""
    found = next(filter(None, map(KB_ASK.search, seen.user_texts)), None)
    return found and tuple(part.strip() for part in found.groups())


def served(seen):
    """The script's policy: the write-up's when the platform asks for one, the staged incident's when a person's text
    holds alert evidence, the knowledge base's tour when one asks for it, the tour otherwise."""
    if asks_for_write_up(seen):
        return write_up_policy(seen)
    if alert_of(seen) is not None:
        return incident_policy(seen)
    asked = kb_asked(seen)
    return tour(seen) if asked is None else kb_tour(seen, asked)


def _offered(seen, name):
    return next((tool for tool in seen.tools if tool.endswith(name)), name)


def _call(seen, name, arguments):
    return {"tool_calls": [{"name": _offered(seen, name), "arguments": arguments}]}


def _uptime(seen, server):
    arguments = {
        "servers": [server],
        "command": "uptime",
        "reason": "See how long the server has run.",
        "expected_effect": "None: it only reads.",
        "undo": "Nothing to undo.",
    }
    return _call(seen, "run_command", arguments)


def _first_server(text):
    """The first server's `name` in the JSON found in `text`, however deep it is wrapped (JSON inside JSON strings),
    or None."""
    decoder = json.JSONDecoder()
    start = 0
    while start < len(text):
        if text[start] not in "{[":
            start += 1
            continue
        try:
            data, end = decoder.raw_decode(text, start)
        except ValueError:
            start += 1
            continue
        name = _server_in(data)
        if name is not None:
            return name
        start = end
    return None


def _server_in(data):
    if isinstance(data, str):
        return _first_server(data)
    if isinstance(data, dict):
        servers = data.get("servers")
        if isinstance(servers, list) and servers and isinstance(servers[0], dict) and "name" in servers[0]:
            return servers[0]["name"]
        inside = data.values()
    elif isinstance(data, list):
        if data and isinstance(data[0], dict) and "name" in data[0]:
            return data[0]["name"]
        inside = data
    else:
        return None
    return next((name for name in map(_server_in, inside) if name is not None), None)


def _text(content):
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if isinstance(content, str):
        return content
    return "" if content is None else json.dumps(content)


def _dicts(items):
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def chat_seen(body):
    """A Chat Completions request's view: a result's tool is its `<tool-data>` line's, else its call's."""
    seen, names = _seen(body), {}
    seen.tools = [(tool.get("function") or {}).get("name") or "" for tool in _dicts(body.get("tools"))]
    for message in _dicts(body.get("messages")):
        role = message.get("role")
        if role == "assistant":
            for call in _dicts(message.get("tool_calls")):
                names[call.get("id")] = (call.get("function") or {}).get("name") or ""
        elif role == "tool":
            text = _text(message.get("content"))
            found = TOOL_LINE.search(text)
            seen.results.append((found.group(1) if found else names.get(message.get("tool_call_id"), ""), text))
        elif role == "user":
            seen.heard(_text(message.get("content")))
    return seen


def anthropic_seen(body):
    """An Anthropic Messages request's view, from the messages' tool_use and tool_result blocks."""
    seen, names = _seen(body), {}
    seen.tools = [tool.get("name") or "" for tool in _dicts(body.get("tools"))]
    for message in _dicts(body.get("messages")):
        content = message.get("content")
        if isinstance(content, str):
            if message.get("role") == "user":
                seen.heard(content)
            continue
        for block in _dicts(content):
            kind = block.get("type")
            if kind == "tool_use":
                names[block.get("id")] = block.get("name") or ""
            elif kind == "tool_result":
                seen.results.append((names.get(block.get("tool_use_id"), ""), _text(block.get("content"))))
            elif kind == "text" and message.get("role") == "user":
                seen.heard(block.get("text") or "")
    return seen


def responses_seen(body):
    """An OpenAI Responses request's view, from its input items; a string input is the person's text."""
    seen, names = _seen(body), {}
    for tool in _dicts(body.get("tools")):
        if tool.get("type") == "function":
            seen.tools.append(tool.get("name") or "")
        elif tool.get("type") == "namespace":
            prefix = (tool.get("name") or "") + NAMESPACE
            seen.tools += [prefix + (inner.get("name") or "") for inner in _dicts(tool.get("tools"))]
    items = body.get("input")
    if isinstance(items, str):
        seen.heard(items)
        return seen
    for item in _dicts(items):
        kind = item.get("type", "message")
        if kind == "function_call":
            names[item.get("call_id")] = item.get("name") or ""
        elif kind == "function_call_output":
            seen.results.append((names.get(item.get("call_id"), ""), _text(item.get("output"))))
        elif kind == "message" and item.get("role") == "user":
            seen.heard(_text(item.get("content")))
    return seen


SEEN = {CHAT: chat_seen, ANTHROPIC: anthropic_seen, RESPONSES: responses_seen}


def _arguments(call):
    return call["arguments"] if isinstance(call["arguments"], str) else json.dumps(call["arguments"])


def _usage(reply):
    usage = {**USAGE, **reply.get("usage", {})}
    return usage["prompt_tokens"], usage["completion_tokens"]


def completion(model, reply, number, first_call):
    """The `number`th OpenAI chat completion, of `reply`; its tool calls are numbered from `first_call`."""
    message = {"role": "assistant", "content": reply.get("text")}
    tool_calls = [
        {
            "id": f"call_{first_call + index}",
            "type": "function",
            "function": {"name": call["name"], "arguments": _arguments(call)},
        }
        for index, call in enumerate(reply.get("tool_calls", []))
    ]
    if tool_calls:
        message["tool_calls"] = tool_calls
    prompt, completed = _usage(reply)
    return {
        "id": f"chatcmpl-stub-{number}",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completed, "total_tokens": prompt + completed},
    }


def message(model, reply, number, first_call):
    """The `number`th Anthropic message, of `reply`; its tool uses are numbered from `first_call`."""
    content = [{"type": "text", "text": reply["text"]}] if reply.get("text") else []
    content += [
        {"type": "tool_use", "id": f"toolu_{first_call + index}", "name": call["name"], "input": _input(call)}
        for index, call in enumerate(reply.get("tool_calls", []))
    ]
    prompt, completed = _usage(reply)
    return {
        "id": f"msg_stub_{number}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": "tool_use" if reply.get("tool_calls") else "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": prompt, "output_tokens": completed},
    }


def _input(call):
    return json.loads(call["arguments"]) if isinstance(call["arguments"], str) else call["arguments"]


def _function_call(call, number):
    """A Responses function call; a namespaced tool's name ("namespace.name") goes out as its namespace and name."""
    namespace, _, name = call["name"].rpartition(NAMESPACE)
    item = {"type": "function_call", "id": f"fc_stub_{number}", "call_id": f"call_{number}", "name": name}
    if namespace:
        item["namespace"] = namespace
    return {**item, "arguments": _arguments(call), "status": "completed"}


def response(model, reply, number, first_call):
    """The `number`th OpenAI response, of `reply`; its function calls are numbered from `first_call`."""
    output = []
    if reply.get("text"):
        output.append({
            "type": "message",
            "id": f"msg_stub_{number}",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": reply["text"], "annotations": []}],
        })
    output += [_function_call(call, first_call + index) for index, call in enumerate(reply.get("tool_calls", []))]
    prompt, completed = _usage(reply)
    return {
        "id": f"resp_stub_{number}",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": model,
        "output": output,
        "usage": {"input_tokens": prompt, "output_tokens": completed, "total_tokens": prompt + completed},
    }


ANSWERS = {CHAT: completion, ANTHROPIC: message, RESPONSES: response}


def chunks(model, reply, full, include_usage):
    """The streamed chunks of `reply`, whose whole completion is `full`: each a dict, or None where the stream fails."""
    base = {"id": full["id"], "object": "chat.completion.chunk", "created": 0, "model": model}

    def chunk(delta, finish_reason=None):
        return {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}

    yield chunk({"role": "assistant"})
    text = reply.get("text") or ""
    for number, piece in enumerate(reply.get("pieces") or PIECE.findall(text)):
        if number == reply.get("fail_after"):
            yield None
            return
        yield chunk({"content": piece})
    message = full["choices"][0]["message"]
    for index, call in enumerate(message.get("tool_calls", [])):
        yield chunk({"tool_calls": [{"index": index, **call}]})
    yield chunk({}, full["choices"][0]["finish_reason"])
    if include_usage:
        yield {**base, "choices": [], "usage": full["usage"]}


def chat_events(streamed):
    """A chat answer's server-sent events, as (frame, is a piece of text)."""
    for event in chunks(streamed.model, streamed.reply, streamed.full, streamed.include_usage):
        piece = event is not None and "content" in (event["choices"] or [{}])[0].get("delta", {})
        yield f"data: {json.dumps(STREAM_ERROR if event is None else event)}\n\n", piece
        if event is None:
            return
    yield "data: [DONE]\n\n", False


def _frame(data):
    return f"event: {data['type']}\ndata: {json.dumps(data)}\n\n"


def _pieces(reply, text):
    return reply.get("pieces") or PIECE.findall(text)


def anthropic_events(streamed):
    """An Anthropic answer's server-sent events, as (frame, is a piece of text)."""
    full, reply = streamed.full, streamed.reply
    start = {**full, "content": [], "stop_reason": None, "usage": {**full["usage"], "output_tokens": 0}}
    yield _frame({"type": "message_start", "message": start}), False
    for index, block in enumerate(full["content"]):
        if block["type"] == "text":
            opened = {"type": "text", "text": ""}
            yield _frame({"type": "content_block_start", "index": index, "content_block": opened}), False
            for piece in _pieces(reply, block["text"]):
                delta = {"type": "text_delta", "text": piece}
                yield _frame({"type": "content_block_delta", "index": index, "delta": delta}), True
        else:
            opened = {**block, "input": {}}
            yield _frame({"type": "content_block_start", "index": index, "content_block": opened}), False
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
            yield _frame({"type": "content_block_delta", "index": index, "delta": delta}), False
        yield _frame({"type": "content_block_stop", "index": index}), False
    delta = {"stop_reason": full["stop_reason"], "stop_sequence": None}
    usage = {"output_tokens": full["usage"]["output_tokens"]}
    yield _frame({"type": "message_delta", "delta": delta, "usage": usage}), False
    yield _frame({"type": "message_stop"}), False


def responses_events(streamed):
    """An OpenAI Responses answer's server-sent events, as (frame, is a piece of text); each event's data carries its
    type and a rising sequence number."""
    full, reply = streamed.full, streamed.reply
    number = iter(range(1 << 30))

    def event(kind, **data):
        return _frame({"type": kind, "sequence_number": next(number), **data})

    pending = {**full, "status": "in_progress", "output": [], "usage": None}
    yield event("response.created", response=pending), False
    yield event("response.in_progress", response=pending), False
    for index, item in enumerate(full["output"]):
        where = {"item_id": item["id"], "output_index": index}
        if item["type"] == "message":
            yield event("response.output_item.added", output_index=index,
                        item={**item, "status": "in_progress", "content": []}), False
            text = item["content"][0]["text"]
            for piece in _pieces(reply, text):
                yield event("response.output_text.delta", **where, content_index=0, delta=piece), True
            yield event("response.output_text.done", **where, content_index=0, text=text), False
        else:
            yield event("response.output_item.added", output_index=index,
                        item={**item, "status": "in_progress", "arguments": ""}), False
            yield event("response.function_call_arguments.delta", **where, delta=item["arguments"]), False
            yield event("response.function_call_arguments.done", **where, arguments=item["arguments"]), False
        yield event("response.output_item.done", output_index=index, item=item), False
    yield event("response.completed", response=full), False


EVENTS = {CHAT: chat_events, ANTHROPIC: anthropic_events, RESPONSES: responses_events}


class ModelStub:
    """Records each POST as {"path", "authorization" (None without the header), "body" (parsed as JSON)} and answers it
    after `delay` seconds: with `status` when it is not 200, otherwise with the next reply. Each connection serves one
    request."""

    def __init__(self, host="127.0.0.1", port=0):
        self._host, self._port = host, port
        self._server = None
        self._writers = set()
        self._tool_calls = 0
        self.port = None
        self.status = 200
        self.delay = 0
        self.script = []
        self.policy = tour
        self.requests = []

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    async def start(self):
        self._server = await asyncio.start_server(self._serve, self._host, self._port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        self._server.close()
        for writer in list(self._writers):
            writer.close()
        await self._server.wait_closed()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    async def _serve(self, reader, writer):
        self._writers.add(writer)
        try:
            await self._handle(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    async def _handle(self, reader, writer):
        request_line = (await reader.readline()).decode("latin-1").split()
        if len(request_line) < 2:
            return
        method, path = request_line[0], request_line[1]
        headers = {}
        while (line := await reader.readline()) not in (b"\r\n", b"\n", b""):
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        if method == "POST":
            try:
                parsed = json.loads(body) if body else None
            except ValueError:
                parsed = body.decode("utf-8", "replace")
            self.requests.append({"path": path, "authorization": headers.get("authorization"), "body": parsed})
            if self.delay:
                await asyncio.sleep(self.delay)
            status, answer = self._answer(path.split("?", 1)[0], parsed if isinstance(parsed, dict) else {})
        elif method == "GET" and path == "/received":
            status, answer = 200, self.requests
        else:
            status, answer = 404, None
        if status == 200 and isinstance(answer, StreamedAnswer):
            await self._stream(writer, answer)
            return
        content = b"" if answer is None else json.dumps(answer).encode()
        head = (
            f"HTTP/1.1 {status} Stub\r\nContent-Type: application/json\r\nContent-Length: {len(content)}\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode("latin-1") + content)
        await writer.drain()

    def _answer(self, path, body):
        if self.status != 200:
            return self.status, {"error": {"message": "The stub's status.", "type": "stub", "code": None}}
        family = next((family for ending, family in ENDINGS if path.rstrip("/").endswith(ending)), None)
        if family is None:
            return 404, None
        if family == COUNT_TOKENS:
            return 200, COUNTED
        if not _dicts(body.get("tools")):
            reply = NO_TOOLS
        elif self.script:
            reply = self.script.pop(0)
        elif self.policy in (tour, served) or family != CHAT:
            reply = self.policy(SEEN[family](body))
        else:
            reply = self.policy(body.get("messages") or [])
        if "status" in reply:
            return reply["status"], {"error": reply.get("error")}
        answer = ANSWERS[family](body.get("model"), reply, len(self.requests), self._tool_calls + 1)
        self._tool_calls += len(reply.get("tool_calls", []))
        if body.get("stream") is True:
            include_usage = (body.get("stream_options") or {}).get("include_usage") is True
            return 200, StreamedAnswer(family, body.get("model"), reply, answer, include_usage)
        return 200, answer

    async def _stream(self, writer, streamed):
        writer.write(b"HTTP/1.1 200 Stub\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
        await writer.drain()
        delay = streamed.reply.get("piece_delay", 0)
        for frame, piece in EVENTS[streamed.family](streamed):
            if delay and piece:
                await asyncio.sleep(delay)
            writer.write(frame.encode())
            await writer.drain()


class StreamedAnswer:
    """A 200 answer sent as server-sent events."""

    def __init__(self, family, model, reply, full, include_usage):
        self.family, self.model, self.reply, self.full = family, model, reply, full
        self.include_usage = include_usage


async def main():
    stub = ModelStub("0.0.0.0", 8091)
    stub.policy = served
    await stub.start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
