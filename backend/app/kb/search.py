"""The knowledge base's search over PostgreSQL. It calls no model."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Float, Text, and_, case, cast, false, func, literal, literal_column, or_, select
from sqlalchemy.dialects.postgresql import REGCONFIG, TSVECTOR
from sqlalchemy.ext.asyncio import AsyncSession

from app.kb.models import KbEntry
from app.kb.terms import Term, searchable

SIMPLE = cast(literal_column("'simple'"), REGCONFIG)
TITLE_FACTOR = 2.0  # a term in a title counts double

_TITLE = literal_column("'{a}'")  # the weight vector_of gives a title's words


def _weighed(value: str, weight: str) -> ColumnElement:
    vector = func.to_tsvector(SIMPLE, cast(searchable(value), Text))
    return func.setweight(vector, literal_column(f"'{weight}'"), type_=TSVECTOR())


def vector_of(title: str, tags: Sequence[str], body: str) -> ColumnElement:
    """An entry's search vector: its title's words weigh A, its tags' B and its body's D. Without language rules, as
    entries may be in any language. PostgreSQL keeps positions up to 16,383, so a phrase after that many words may be
    missed; its single words are not."""
    concat = _weighed(title, "A").op("||", return_type=TSVECTOR())(_weighed(" ".join(tags), "B"))
    return concat.op("||", return_type=TSVECTOR())(_weighed(body, "D"))


@dataclass(frozen=True)
class Keywords:
    """What a query's terms say of an entry: whether it holds any, all, or a code term, and its keyword score."""

    any: ColumnElement[bool]
    every: ColumnElement[bool]
    code: ColumnElement[bool]
    score: ColumnElement[float]


async def keywords(db: AsyncSession, conditions: Sequence[ColumnElement[bool]], terms: Sequence[Term]) -> Keywords:
    """The terms weighed by how rare each is among the entries of `conditions`. There is at least one term."""
    queries = [func.phraseto_tsquery(SIMPLE, cast(term.text, Text)) for term in terms]
    held = [KbEntry.search.bool_op("@@")(query) for query in queries]
    counted = select(func.count(), *(func.count().filter(holds) for holds in held)).select_from(KbEntry)
    total, *holding = (await db.execute(counted.where(*conditions))).one()
    score: ColumnElement[float] = literal(0.0, Float)
    for query, holds, count in zip(queries, held, holding, strict=True):
        weight = math.log(1 + (total - count + 0.5) / (count + 0.5))
        in_title = func.ts_filter(KbEntry.search, _TITLE, type_=TSVECTOR()).bool_op("@@")(query)
        score = score + case(
            (in_title, literal(weight * TITLE_FACTOR, Float)),
            (holds, literal(weight, Float)),
            else_=literal(0.0, Float),
        )
    codes = [holds for holds, term in zip(held, terms, strict=True) if term.code]
    return Keywords(any=or_(*held), every=and_(*held), code=or_(false(), *codes), score=score)
