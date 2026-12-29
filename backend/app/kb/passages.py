"""Splits an entry's body into passages, the pieces that each get an embedding: at headings and blank lines, then at
line ends, then at spaces. A passage is a start and an end in the body, so no text is copied. Pure."""

import re
from collections.abc import Iterator

PASSAGE = 1200  # the most characters of one passage
SHORT = 200  # a heading starts a new passage only once the one before it is this long
_HEADING = re.compile(r"#{1,6}\s")


def split(body: str) -> list[tuple[int, int]]:
    """The body's passages in order, at least one."""
    spans: list[tuple[int, int]] = []
    start = end = 0  # the passage being filled
    for block_start, block_end, heading in _blocks(body):
        too_long = block_end - start > PASSAGE
        if end > start and (too_long or (heading and end - start >= SHORT)):
            spans.append((start, end))
            start = block_start
        while block_end - start > PASSAGE:
            cut = _cut(body, start)
            spans.append((start, cut))
            start = cut
        end = block_end
    spans.append((start, end))
    return [trimmed for span in spans if (trimmed := _trim(body, *span))] or [(0, len(body))]


def _blocks(body: str) -> Iterator[tuple[int, int, bool]]:
    """The body's blocks: one starts at a heading and after a blank line. Each says whether it starts with a heading."""
    start = at = 0
    heading = blank = False
    for line in body.splitlines(keepends=True):
        is_heading = _HEADING.match(line) is not None
        if at > start and (blank or is_heading):
            yield start, at, heading
            start = at
        if at == start:
            heading = is_heading
        blank = not line.strip()
        at += len(line)
    if at > start:
        yield start, at, heading


def _cut(body: str, start: int) -> int:
    window = body[start : start + PASSAGE]
    return start + ((window.rfind("\n") + 1) or (window.rfind(" ") + 1) or PASSAGE)


def _trim(body: str, start: int, end: int) -> tuple[int, int] | None:
    text = body[start:end]
    if not text.strip():
        return None
    return start + len(text) - len(text.lstrip()), end - (len(text) - len(text.rstrip()))
