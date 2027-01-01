"""Turns Meilisearch's answer into results: the marked text as pieces, never as HTML, and only the listed details. A
document's other fields, its reader list among them, never leave the backend. Pure, but for the random marks."""

import re
import secrets
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from app.kb.terms import EXCERPT, LEAD, Piece
from app.search.indexes import INDEX_OF, INDEXES
from app.search.schemas import ExcerptOut, ExcerptPiece, ResultOut, SearchIn, SearchOut

DETAILS: dict[str, tuple[str, ...]] = {
    "server": ("address", "os", "role", "group", "tags"),
    "server_group": ("description",),
    "kb_entry": ("kind", "tags", "servers"),
    "agent_session": ("person", "servers"),
    "remote_session": ("person", "servers", "account"),
    "proposal": ("state", "servers"),
    "secret": ("kind", "env_var"),
    "user": ("email", "role", "disabled"),
    "audit_event": ("actor", "action", "result"),
}
_SPACE = re.compile(r"\s+")
_JOINT = re.compile(r"[^\w\s]|_")  # the one mark between two matches that are one word to a person: web-01


@dataclass(frozen=True)
class Marks:
    """What Meilisearch puts around a match."""

    before: str
    after: str


def fresh_marks() -> Marks:
    """Random for each request, so no document can hold them."""
    token = secrets.token_hex(16)
    return Marks(f"<{token}>", f"</{token}>")


def _joined(pieces: list[Piece]) -> list[Piece]:
    out: list[Piece] = []
    for piece in pieces:
        if piece.match and out:
            if out[-1].match:
                piece = Piece(out.pop().text + piece.text, True)
            elif len(out) > 1 and out[-2].match and _JOINT.fullmatch(out[-1].text):
                joint, left = out.pop(), out.pop()
                piece = Piece(left.text + joint.text + piece.text, True)
        out.append(piece)
    return out


def pieces_of(text: str, marks: Marks) -> list[Piece]:
    first, *marked = text.split(marks.before)
    pieces = [Piece(first, False)]
    for part in marked:
        match, _, rest = part.partition(marks.after)
        pieces += [Piece(match, True), Piece(rest, False)]
    return _joined([piece for piece in pieces if piece.text])


def cut(pieces: Sequence[Piece]) -> list[Piece]:
    """About EXCERPT characters on one line, from a little before the first match, or from the start without one."""
    flat = [Piece(_SPACE.sub(" ", piece.text), piece.match) for piece in pieces]
    first = 0
    for piece in flat:
        if piece.match:
            break
        first += len(piece.text)
    else:
        first = 0
    start = max(0, first - LEAD)
    end, at, out = start + EXCERPT, 0, []
    for piece in flat:
        part = piece.text[max(0, start - at) : max(0, end - at)]
        at += len(piece.text)
        if part:
            out.append(Piece(part, piece.match))
    if start > 0:
        out.insert(0, Piece("…", False))
    if at > end:
        out.append(Piece("…", False))
    return out


def _out(pieces: Sequence[Piece]) -> list[ExcerptPiece]:
    return [ExcerptPiece(**asdict(piece)) for piece in pieces]


def _excerpt(type_: str, formatted: dict, marks: Marks) -> ExcerptOut | None:
    for name in INDEXES[INDEX_OF[type_]].searchable:
        if name == "title":
            continue
        value = formatted.get(name)
        for text in value if isinstance(value, list) else [value]:
            if isinstance(text, str) and marks.before in text:
                return ExcerptOut(field=name, pieces=_out(cut(pieces_of(text, marks))))
    return None


def _result(found: dict, marks: Marks) -> ResultOut:
    formatted = found["_formatted"]
    return ResultOut(
        type=found["type"],
        id=found["id"],
        title=_out(pieces_of(formatted["title"], marks)),
        excerpt=_excerpt(found["type"], formatted, marks),
        details={name: found.get(name) for name in DETAILS[found["type"]]},
        updated_at=datetime.fromtimestamp(found["updated_at"], UTC),
    )


def answer_of(found: dict, asked: SearchIn, marks: Marks) -> SearchOut:
    counts: Counter[str] = Counter()
    for facets in found["facetsByIndex"].values():
        counts.update({name: n for name, n in facets["distribution"].get("type", {}).items() if n})
    return SearchOut(
        items=[_result(one, marks) for one in found["hits"]],
        total=counts.total(), counts=dict(counts), page=asked.page, limit=asked.limit,
    )


def nothing(asked: SearchIn) -> SearchOut:
    return SearchOut(items=[], total=0, counts={}, page=asked.page, limit=asked.limit)
