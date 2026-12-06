"""The output: redacted whole, then cut to the cap (PRD §10.4).

The executor keeps the first cap + margin bytes a command prints. A text cut before it is redacted can end with half a
value that nothing recognises, so the whole kept text is redacted first. When the command printed more than was kept,
a value cut in two by the keeping can only stand in the last margin bytes, so those are dropped before the cut.

No message or repr holds the output. Pure: no I/O."""

import hashlib
from dataclasses import dataclass

from app.vault.redactor import Redactor


def margin_for(longest: int) -> int:
    """0 without secrets (longest == 0), else 18 * longest + 16.

    No form of a value is longer: the longest spelling of a byte is 6 bytes (a JSON \\uXXXX), and URL-encoding writes
    each of those as %XX, 3 bytes each. The 16 bytes are slack for what a find may take around a form (base64 letters
    and padding)."""
    return 0 if longest == 0 else 18 * longest + 16


@dataclass(frozen=True, repr=False)
class Cut:
    output: bytes  # redacted, at most cap bytes
    truncated: bool
    sha256: str  # hex of output


def redact_and_cut(kept: bytes, total: int, cap: int, margin: int, redactor: Redactor | None) -> Cut:
    """Redact all of kept, drop its last margin bytes when total > len(kept), then cut it to cap.
    truncated when total > cap; sha256 is the hex digest of the returned bytes."""
    redacted = redactor.redact_bytes(kept) if redactor else kept
    if total > len(kept) and margin:
        redacted = redacted[: max(0, len(redacted) - margin)]
    output = redacted[:cap]
    return Cut(output, total > cap, hashlib.sha256(output).hexdigest())
