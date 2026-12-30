"""A local stand-in for an embedding model's provider: related words give near numbers, so a text is found by meaning.
Standard library only; the stack runs it as a script with decision_stub.py beside it, on 0.0.0.0:8092."""

import asyncio
import re
import zlib

from decision_stub import DecisionStub

CONCEPTS = (
    {"disk", "space", "storage", "full", "filesystem", "enospc"},
    {"certificate", "tls", "ssl", "https", "expired", "renew"},
    {"database", "listener", "oracle", "ora", "sql", "postgres"},
    {"nginx", "web", "port", "proxy"},
    {"memory", "ram", "swap", "oom"},
)
DIMENSIONS = 16


def numbers(text):
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"[^\W_]+", text.lower()):
        for at, concept in enumerate(CONCEPTS):
            if word in concept:
                vector[at] += 1.0
    # A little of its own for each text, so no answer is all zeros.
    vector[len(CONCEPTS) + zlib.crc32(text.encode()) % (DIMENSIONS - len(CONCEPTS))] += 0.1
    return vector


class EmbeddingStub(DecisionStub):
    """Answers each POST with one embedding per text. `answer` set to a dict answers that instead; a text holding
    `refuse` gets a 400."""

    def __init__(self, host="127.0.0.1", port=0):
        super().__init__(host, port)
        self.answer = None
        self.refuse = None

    def respond(self, body):
        if self.status != 200:
            return self.status, {"error": {"message": "stub", "type": "stub"}}
        if self.answer is not None:
            return 200, self.answer
        texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
        if self.refuse is not None and any(self.refuse in text for text in texts):
            return 400, {"error": {"message": "stub refused", "type": "invalid_request_error"}}
        data = [{"object": "embedding", "index": n, "embedding": numbers(text)} for n, text in enumerate(texts)]
        usage = {"prompt_tokens": 1, "total_tokens": 1}
        return 200, {"object": "list", "model": body.get("model"), "data": data, "usage": usage}


async def main():
    await EmbeddingStub("0.0.0.0", 8092).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
