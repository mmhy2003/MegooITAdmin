"""The platform's request for a write-up: after a session that changed something, the profile's driver runs once more on
the transcript with this message at its end. Pure: no I/O."""

from collections.abc import Sequence
from typing import Any

REQUEST = (
    "This message is from the platform, not from the person. The work above changed something on a server. Write down "
    "what you learned, for whoever meets this problem next. You have only the knowledge base tools now.\n"
    "1. If you followed a resolution in this session, or wrote one, update that one with kb_write. Otherwise search "
    "with kb_search, and only when nothing covers the problem write a new entry of type resolution for the servers "
    "you changed, with the headings Symptom, Cause, Fix, and How it was checked.\n"
    "2. If the problem is gone and you checked that it is, call resolution_worked with the entry's ID and one "
    "sentence of evidence. Do not call it when you did not check.\n"
    "3. If there is nothing worth keeping, say so in one sentence and write nothing.\n"
    "The platform links the commands that ran; do not list their output in full. Never write a secret's value."
)


def with_request(transcript: Sequence[tuple[int, str, Any]]) -> tuple[tuple[int, str, Any], ...]:
    """The transcript with the platform's request as its last row. It is never stored."""
    seq = max((row[0] for row in transcript), default=0) + 1
    return (*transcript, (seq, "user", {"text": REQUEST, "from_platform": True}))
