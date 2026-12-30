"""The words of the knowledge base's search, in entries and queries alike: a run of letters and digits is a word, and
anything else is a break. Pure."""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

MAX_TERMS = 32
CODE_CAPITALS = 4  # a term with a digit, or this many capitals (ENOSPC), is a code term
EXCERPT = 240  # characters of an excerpt, without its "…"
LEAD = 60  # characters of it before the first match

_WORD = re.compile(r"[^\W_]+")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Term:
    """One part of a query between spaces. Its words must follow each other in an entry: ORA-12541 is "ora 12541"."""

    words: tuple[str, ...]
    code: bool

    @property
    def text(self) -> str:
        return " ".join(self.words)


@dataclass(frozen=True)
class Piece:
    text: str
    match: bool


def words(text: str) -> list[str]:
    return [word.lower() for word in _WORD.findall(text)]


def searchable(text: str) -> str:
    """The text as the search vector takes it: its words with one space between them."""
    return " ".join(words(text))


def terms_of(query: str) -> list[Term]:
    """The query's terms, each once, in order. A query of punctuation alone has none."""
    found: dict[tuple[str, ...], Term] = {}
    for part in query.split():
        parts = tuple(words(part))
        if parts:
            code = any(c.isdigit() for c in part) or sum(c.isupper() for c in part) >= CODE_CAPITALS
            found.setdefault(parts, Term(parts, code))
    return list(found.values())[:MAX_TERMS]


def _matches(body: str, terms: Sequence[Term]) -> list[tuple[int, int, int]]:
    """Each place a term is found, in order: its start, its end and the term's number."""
    tokens = [(m.group().lower(), m.start(), m.end()) for m in _WORD.finditer(body)]
    starting = defaultdict(list)
    for number, term in enumerate(terms):
        starting[term.words[0]].append((number, term.words))
    found = []
    for at, (word, start, _) in enumerate(tokens):
        for number, wanted in starting.get(word, ()):
            here = tokens[at : at + len(wanted)]
            if tuple(token[0] for token in here) == wanted:
                found.append((start, here[-1][2], number))
    return found


def _best(matches: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    """The first match with the most different terms close after it."""
    best, most = matches[0], 0
    for at, match in enumerate(matches):
        near = set()
        for later in range(at, len(matches)):  # not a slice: a copy per match is slow in a body full of matches
            _, end, number = matches[later]
            if end > match[0] + EXCERPT - LEAD:
                break
            near.add(number)
        if len(near) > most:
            best, most = match, len(near)
    return best


def excerpt(body: str, terms: Sequence[Term], start: int = 0) -> list[Piece]:
    """About EXCERPT characters of the body on one line, around the place with the most terms, each match a piece of
    its own. Without a match it is the text from `start`."""
    matches = _matches(body, terms)
    keep = start
    if matches:
        first = _best(matches)
        keep = first[1]
        start = max(0, first[0] - LEAD)
        if start > 0 and (space := _SPACE.search(body, start, first[0])):
            start = space.end()
    end = min(len(body), start + EXCERPT)
    if end < len(body):
        cut = max(body.rfind(" ", start, end), body.rfind("\n", start, end))
        if cut > max(keep, start):
            end = cut
    pieces, at = [], start
    for left, right, _ in matches:
        if left >= at and right <= end:
            pieces += [Piece(body[at:left], False), Piece(body[left:right], True)]
            at = right
    pieces.append(Piece(body[at:end], False))
    if start > 0:
        pieces.insert(0, Piece("…", False))
    if body[end:].strip():
        pieces.append(Piece("…", False))
    flat = [Piece(_SPACE.sub(" ", piece.text), piece.match) for piece in pieces]
    return [piece for piece in flat if piece.text]
