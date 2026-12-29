"""The knowledge base's search over PostgreSQL. It calls no model."""

from collections.abc import Sequence

from sqlalchemy import ColumnElement, Text, cast, func, literal_column
from sqlalchemy.dialects.postgresql import REGCONFIG, TSVECTOR

from app.kb.terms import searchable

SIMPLE = cast(literal_column("'simple'"), REGCONFIG)


def _weighed(value: str, weight: str) -> ColumnElement:
    vector = func.to_tsvector(SIMPLE, cast(searchable(value), Text))
    return func.setweight(vector, literal_column(f"'{weight}'"), type_=TSVECTOR())


def vector_of(title: str, tags: Sequence[str], body: str) -> ColumnElement:
    """An entry's search vector: its title's words weigh A, its tags' B and its body's D. Without language rules, as
    entries may be in any language. PostgreSQL keeps positions up to 16,383, so a phrase after that many words may be
    missed; its single words are not."""
    concat = _weighed(title, "A").op("||", return_type=TSVECTOR())(_weighed(" ".join(tags), "B"))
    return concat.op("||", return_type=TSVECTOR())(_weighed(body, "D"))
