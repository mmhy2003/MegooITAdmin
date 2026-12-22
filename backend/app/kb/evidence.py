"""The evidence blocks of an entry's body: the one definition of how server output is stored (PRD §11.4).

An evidence block is a code fence whose info string's first word is `evidence`; the rest of the info string is its
label. Fences follow CommonMark: up to three spaces of indentation, three or more backticks or tildes, and a closing
fence of the same character, at least as long, followed only by spaces or tabs. Any other fence is skipped whole, so
an evidence fence inside it is not a block, and when it is never closed it runs to the end of the body.

Pure: no I/O, no logging."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

_OPENING = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
_EVIDENCE = re.compile(r"evidence(?:[ \t](?P<label>.*))?$")


@dataclass(frozen=True)
class EvidenceBlock:
    label: str  # the info string after the word 'evidence', stripped
    text: str  # the lines between the fences, joined by \n
    start_line: int  # 0-based line of the opening fence
    end_line: int  # 0-based line of the closing fence


@dataclass(frozen=True)
class _Fence:
    info: str
    start_line: int
    end_line: int | None  # None when the fence is never closed


def _fences(lines: list[str]) -> Iterator[_Fence]:
    i = 0
    while i < len(lines):
        opening = _OPENING.match(lines[i])
        if opening is None or (opening["fence"][0] == "`" and "`" in opening["info"]):
            i += 1
            continue
        fence = opening["fence"]
        closing = re.compile(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        end = next((j for j in range(i + 1, len(lines)) if closing.match(lines[j])), None)
        yield _Fence(info=opening["info"].strip(), start_line=i, end_line=end)
        if end is None:
            return
        i = end + 1


def _label(info: str) -> str | None:
    """The label of an evidence fence's info string, or None when the fence is not evidence."""
    evidence = _EVIDENCE.match(info)
    return (evidence["label"] or "").strip() if evidence else None


def blocks(body: str) -> list[EvidenceBlock]:
    lines = body.split("\n")
    return [
        EvidenceBlock(label=label, text="\n".join(lines[fence.start_line + 1:fence.end_line]),
                      start_line=fence.start_line, end_line=fence.end_line)
        for fence in _fences(lines)
        if fence.end_line is not None and (label := _label(fence.info)) is not None
    ]


def unclosed(body: str) -> bool:
    """An evidence fence is opened and never closed."""
    return any(fence.end_line is None and _label(fence.info) is not None for fence in _fences(body.split("\n")))
