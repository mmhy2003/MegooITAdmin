"""A local stand-in for an agent's model provider: an HTTP server that records the POSTs it gets and answers
`POST …/chat/completions` with an OpenAI chat completion. Standard library only, so the stack runs this file as a script
in a plain Python image: `python model_stub.py` serves the tour on 0.0.0.0:8091, and `GET /received` tells what it has
received.

A reply is {"text": str} or {"tool_calls": [{"name", "arguments"}]}, with an optional
"usage": {"prompt_tokens", "completion_tokens"} (11 and 7 by default), or {"status": int, "error": {...}}. The replies
of `script` are served in order; once it is empty, `policy` answers (the tour unless a test sets another). The tour
lists the servers, runs `uptime` on the first one, then says so; when a person's message says "twice", it runs `uptime`
twice before it says so.

A request with "stream": true gets its 200 answer as server-sent events: the role, the text's pieces, the tool calls,
the finish reason, the usage (when "stream_options" asks for it), then [DONE]. Such a reply may also carry
"pieces": [str] (the text's pieces; by default it is split after each run of spaces), "piece_delay": float (seconds
slept before each piece) and "fail_after": int (after that many pieces, an error event, and the stream closes)."""

import asyncio
import json
import re

USAGE = {"prompt_tokens": 11, "completion_tokens": 7}
TOOL_LINE = re.compile(r'<tool-data[^>\n]*\btool="([^"]*)"')
PIECE = re.compile(r"\S+\s*|\s+")
STREAM_ERROR = {"error": {"message": "The stub failed mid-answer.", "type": "stub"}}


def tour(messages):
    """The tour's reply to the request's messages."""
    tool_messages = [message for message in messages if message.get("role") == "tool"]
    if not tool_messages:
        return {"tool_calls": [{"name": "list_servers", "arguments": {}}]}
    contents = [_text(message.get("content")) for message in tool_messages]
    tools = [_tool_of(content) for content in contents]
    listed = next((content for content, tool in zip(contents, tools) if tool == "list_servers"), None)
    if tools[-1] == "list_servers":
        return _uptime(_first_server(contents[-1]))
    twice = any("twice" in _text(message.get("content")) for message in messages if message.get("role") == "user")
    if tools[-1] == "run_command" and twice and tools.count("run_command") < 2 and listed is not None:
        return _uptime(_first_server(listed))
    return {"text": "uptime ran."}


def _tool_of(content):
    found = TOOL_LINE.search(content)
    return found.group(1) if found else None


def _uptime(server):
    return {
        "tool_calls": [
            {
                "name": "run_command",
                "arguments": {
                    "servers": [server],
                    "command": "uptime",
                    "reason": "See how long the server has run.",
                    "expected_effect": "None: it only reads.",
                    "undo": "Nothing to undo.",
                },
            }
        ]
    }


def _text(content):
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def _first_server(content):
    """The `name` of the first server in the tool data's JSON, or None."""
    start = content.find("{", content.find("\n") + 1)
    if start < 0:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(content[start:])
    except ValueError:
        return None
    servers = data.get("servers") if isinstance(data, dict) else data
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        return servers[0].get("name")
    return None


def completion(model, reply, number, first_call):
    """The `number`th OpenAI chat completion, of `reply`; its tool calls are numbered from `first_call`."""
    message = {"role": "assistant", "content": reply.get("text")}
    tool_calls = [
        {
            "id": f"call_{first_call + index}",
            "type": "function",
            "function": {
                "name": call["name"],
                "arguments": call["arguments"] if isinstance(call["arguments"], str) else json.dumps(call["arguments"]),
            },
        }
        for index, call in enumerate(reply.get("tool_calls", []))
    ]
    if tool_calls:
        message["tool_calls"] = tool_calls
    usage = {**USAGE, **reply.get("usage", {})}
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    return {
        "id": f"chatcmpl-stub-{number}",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": usage,
    }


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
            status, answer = self._answer(path, parsed if isinstance(parsed, dict) else {})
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
        if not path.rstrip("/").endswith("/chat/completions"):
            return 404, None
        reply = self.script.pop(0) if self.script else self.policy(body.get("messages") or [])
        if "status" in reply:
            return reply["status"], {"error": reply.get("error")}
        answer = completion(body.get("model"), reply, len(self.requests), self._tool_calls + 1)
        self._tool_calls += len(reply.get("tool_calls", []))
        if body.get("stream") is True:
            include_usage = (body.get("stream_options") or {}).get("include_usage") is True
            return 200, StreamedAnswer(body.get("model"), reply, answer, include_usage)
        return 200, answer

    async def _stream(self, writer, streamed):
        writer.write(b"HTTP/1.1 200 Stub\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
        await writer.drain()
        delay = streamed.reply.get("piece_delay", 0)
        for event in chunks(streamed.model, streamed.reply, streamed.full, streamed.include_usage):
            if delay and event is not None and "content" in (event["choices"] or [{}])[0].get("delta", {}):
                await asyncio.sleep(delay)
            writer.write(f"data: {json.dumps(STREAM_ERROR if event is None else event)}\n\n".encode())
            await writer.drain()
            if event is None:
                return
        writer.write(b"data: [DONE]\n\n")
        await writer.drain()


class StreamedAnswer:
    """A 200 answer sent as server-sent events."""

    def __init__(self, model, reply, full, include_usage):
        self.model, self.reply, self.full, self.include_usage = model, reply, full, include_usage


async def main():
    await ModelStub("0.0.0.0", 8091).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
