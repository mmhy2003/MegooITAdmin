"""Full-text search of the audit log: every word of the search is found somewhere in an event's text, as part of a
word or a path. The trigram index on SEARCH_TEXT serves it, which is why a word needs three characters."""

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_

from app.audit.models import SEARCH_TEXT

MIN_WORD, MAX_WORDS, MAX_CHARS = 3, 8, 200


def words(q: str) -> list[str]:
    """The words of a search, split on whitespace. Too long a search or too short a word is refused with 422."""
    found = q.split()
    if len(q) > MAX_CHARS or len(found) > MAX_WORDS:
        raise HTTPException(422, "search_too_long")
    if any(len(word) < MIN_WORD for word in found):
        raise HTTPException(422, "search_too_short")
    return found


def escape(word: str) -> str:
    """The word with LIKE's wildcards and its escape character taken literally."""
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_condition(q: str) -> ColumnElement[bool]:
    """The events whose text holds every word of the search, without regard to case."""
    return and_(*(SEARCH_TEXT.ilike(f"%{escape(word)}%", escape="\\") for word in words(q)))
