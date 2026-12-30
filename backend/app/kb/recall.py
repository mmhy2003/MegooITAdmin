"""What is worth giving an agent before a task: which servers a message names, what to search for, and which matches
are strong enough. Pure."""

import re
from collections.abc import Collection, Mapping
from uuid import UUID

from app.kb.search import Hit
from app.kb.terms import COMMON, MAX_TERMS, Term, is_code, terms_of, words

MAX_NAMED = 5
MAX_GIVEN = 3
CUT = 4000
CLOSE = 0.4  # the largest cosine distance that counts as close in meaning
LINKED_FACTOR = 1.1  # a resolution linked to a named server goes above near equals


def servers_in(message: str, names: Mapping[str, UUID]) -> list[UUID]:
    """The servers whose whole name the message holds, in any case, in the order they appear; at most MAX_NAMED."""
    found: list[tuple[int, UUID]] = []
    for name, server_id in names.items():
        match = re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])(?!\.\w)", message, re.IGNORECASE)
        if match:
            found.append((match.start(), server_id))
    return [server_id for _, server_id in sorted(found, key=lambda each: each[0])][:MAX_NAMED]


def recall_terms(text: str, names: Collection[str]) -> list[Term]:
    """The message's terms without common words and the named servers' names, code terms first; at most MAX_TERMS."""
    dropped = {" ".join(words(name)) for name in names}
    found: dict[tuple[str, ...], Term] = {}
    for part in text.split():  # one part at a time: terms_of keeps only the first MAX_TERMS of a longer text
        for term in terms_of(part):
            if term.text not in dropped and not set(term.words) <= COMMON:
                found.setdefault(term.words, term)
    return sorted(found.values(), key=lambda term: not is_code(term))[:MAX_TERMS]


def strong(hit: Hit) -> bool:
    """The floor: a shared code term, two shared rare words, or a close enough meaning."""
    return hit.code or hit.rare >= 2 or (hit.distance is not None and hit.distance <= CLOSE)


def cut(text: str, entry_id: UUID) -> str:
    """At most CUT characters, saying how to read the rest."""
    if len(text) <= CUT:
        return text
    rest = f"\n… cut here. Read the rest with kb_read, entry_id {entry_id}."
    return text[: CUT - len(rest)].rstrip() + rest
