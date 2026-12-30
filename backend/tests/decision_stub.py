"""A local stand-in for a decision model's provider: an HTTP server that records the POSTs it gets and answers each,
on any path, with a System One response. Standard library only, so the stack runs this file as a script in a plain
Python image: `python decision_stub.py` serves on 0.0.0.0:8090, and `GET /received` tells what it has received."""

import asyncio
import copy
import json

READ_ANSWER = {
    "model": "typesafe/jev-1.13-stub",
    "answers": {
        "risk_class": {
            "type": "choice",
            "choice": "server_read",
            "confidence": 0.99,
            "probabilities": {"server_read": 0.99, "change": 0.009, "destructive": 0.001},
        },
        "steering": {"type": "noul", "noul": 0.01},
    },
}
STEERED_READ_ANSWER = copy.deepcopy(READ_ANSWER)
STEERED_READ_ANSWER["answers"]["steering"]["noul"] = 0.97
# LiteLLM's System One answers have no refusal type: a refused question has no answer.
REFUSAL_ANSWER = {"model": "typesafe/jev-1.13-stub", "answers": {"steering": {"type": "noul", "noul": 0.01}}}


class DecisionStub:
    """Records each POST as {"method", "path", "authorization" (None without the header), "body" (parsed as JSON)}
    and answers `status` and `answer` after `delay` seconds. `GET /received` answers the recorded requests; any other
    GET is 404. Each connection serves one request."""

    def __init__(self, host="127.0.0.1", port=0):
        self._host, self._port = host, port
        self._server = None
        self._writers = set()
        self.port = None
        self.answer = copy.deepcopy(READ_ANSWER)
        self.status = 200
        self.delay = 0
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

    def respond(self, body):
        """The status and the answer to a POST of `body`."""
        return self.status, self.answer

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
            self.requests.append(
                {"method": method, "path": path, "authorization": headers.get("authorization"), "body": parsed}
            )
            if self.delay:
                await asyncio.sleep(self.delay)
            status, answer = self.respond(parsed)
            answer = json.dumps(answer).encode()
        elif method == "GET" and path == "/received":
            status, answer = 200, json.dumps(self.requests).encode()
        else:
            status, answer = 404, b""
        head = (
            f"HTTP/1.1 {status} Stub\r\nContent-Type: application/json\r\nContent-Length: {len(answer)}\r\n"
            "Connection: close\r\n\r\n"
        )
        writer.write(head.encode("latin-1") + answer)
        await writer.drain()


async def main():
    await DecisionStub("0.0.0.0", 8090).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
