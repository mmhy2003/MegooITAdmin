"""The knowledge base's search over PostgreSQL: by words, by meaning, and the two merged into one ranked list. It calls
no model: a caller that has one passes the query's embedding."""

import math
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Float,
    Row,
    Text,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    literal_column,
    not_,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import REGCONFIG, TSVECTOR, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.inventory.models import Server
from app.kb.models import SUMMARY, KbEntry, KbEntryServer, KbPassage
from app.kb.stale import fresh
from app.kb.terms import Term, searchable

SIMPLE = cast(literal_column("'simple'"), REGCONFIG)

# How search ranks.
RANK_OFFSET = 60  # each part, words and meaning, gives 1 / (RANK_OFFSET + rank)
CODE_FACTOR = 2.0  # the keyword part of an entry that holds a code term counts double
TITLE_FACTOR = 2.0  # a term in a title counts double
VERIFIED_FACTOR = 1.1  # a verified entry that is not stale goes above near equals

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


@dataclass(frozen=True)
class Scope:
    """Where to search. Platform entries are always in it, unless the type or the tags leave them out. An interaction
    summary is in it only for its reader, or for one who reads them all, and only when every group its session touched
    is."""

    groups: frozenset[UUID] | None  # None: every group
    closed: frozenset[UUID] = frozenset()  # never searched, also when in `groups`
    servers: tuple[Server, ...] = ()  # when given: their entries, and their groups' entries that link no server
    type: str | None = None
    tags: tuple[str, ...] = ()
    reader: UUID | None = None  # whose summaries; None: nobody's
    reads_all: bool = False  # everyone's summaries


@dataclass(frozen=True)
class QueryEmbedding:
    numbers: list[float]
    generation: int


@dataclass(frozen=True)
class Hit:
    entry_id: UUID
    score: float
    words: bool
    meaning: bool
    passage: tuple[int, int] | None  # the closest passage's place in the body, when meaning search found the entry


def conditions(scope: Scope) -> list[ColumnElement[bool]]:
    found = [or_(and_(*_entries(scope)), and_(*_summaries(scope)))]
    if scope.type is not None:
        found.append(KbEntry.type == scope.type)
    if scope.tags:
        found.append(KbEntry.tags.contains(list(scope.tags)))
    return found


def _linked_to(servers: Sequence[Server]) -> ColumnElement[bool]:
    ids = [server.id for server in servers]
    return KbEntry.id.in_(select(KbEntryServer.entry_id).where(KbEntryServer.server_id.in_(ids)))


def _entries(scope: Scope) -> list[ColumnElement[bool]]:
    """Every entry of the scope but the summaries."""
    platform = KbEntry.server_group_id.is_(None)
    found = [KbEntry.type != SUMMARY]
    if scope.groups is not None:
        found.append(or_(platform, KbEntry.server_group_id.in_(scope.groups)))
    if scope.closed:
        found.append(or_(platform, KbEntry.server_group_id.not_in(scope.closed)))
    if scope.servers:
        groups = {server.server_group_id for server in scope.servers}
        unlinked = and_(KbEntry.server_group_id.in_(groups), KbEntry.id.not_in(select(KbEntryServer.entry_id)))
        found.append(or_(platform, _linked_to(scope.servers), unlinked))
    return found


def _summaries(scope: Scope) -> list[ColumnElement[bool]]:
    """The summaries of the scope. A summary has no group of its own: the groups its session touched count."""
    found = [KbEntry.type == SUMMARY]
    if not scope.reads_all:
        # A summary whose person was deleted has no reader: it must not match a scope without one.
        found.append(false() if scope.reader is None else KbEntry.reader_user_id == scope.reader)
    if scope.groups is not None:
        found.append(KbEntry.touched_group_ids.contained_by(list(scope.groups)))
    if scope.closed:
        found.append(not_(KbEntry.touched_group_ids.overlap(list(scope.closed))))
    if scope.servers:
        found.append(_linked_to(scope.servers))
    return found


async def _nearest(
    db: AsyncSession, conditions: Sequence[ColumnElement[bool]], asked: QueryEmbedding, now: datetime
) -> Sequence[Row]:
    """Each ready entry's closest passage. A passage with another number of dimensions is never compared: the CASE
    holds whatever order PostgreSQL checks the conditions in."""
    fits = func.vector_dims(KbPassage.embedding) == len(asked.numbers)
    distance = case((fits, KbPassage.embedding.cosine_distance(asked.numbers))).label("distance")
    verified = fresh(now).label("fresh")
    query = (
        select(KbEntry.id, KbEntry.updated_at, verified, KbPassage.start_at, KbPassage.end_at, distance)
        .join(KbPassage, and_(KbPassage.entry_id == KbEntry.id, KbPassage.version == KbEntry.current_version))
        .where(*conditions, KbPassage.generation == asked.generation, fits)
        .ext(distinct_on(KbEntry.id))
        .order_by(KbEntry.id, distance, KbPassage.number)
    )
    return (await db.execute(query)).all()


def _ranked(rows: Sequence[Row], value: Callable[[Row], float]) -> Iterator[tuple[int, Row]]:
    """The rows by value, lowest first, with their ranks from 1. Equal values share a rank."""
    rank, last = 0, None
    for place, row in enumerate(sorted(rows, key=value), start=1):
        if value(row) != last:
            rank, last = place, value(row)
        yield rank, row


async def search(
    db: AsyncSession,
    conditions: Sequence[ColumnElement[bool]],
    terms: Sequence[Term],
    embedding: QueryEmbedding | None,
    now: datetime,
) -> list[Hit]:
    """The entries of `conditions` that hold a term or, with the query's embedding, have passages to compare; best
    first."""
    points: dict[UUID, float] = defaultdict(float)
    seen: dict[UUID, Row] = {}
    by_words: set[UUID] = set()
    places: dict[UUID, tuple[int, int]] = {}
    if terms:
        found = await keywords(db, conditions, terms)
        verified, score, code = fresh(now).label("fresh"), found.score.label("score"), found.code.label("code")
        query = select(KbEntry.id, KbEntry.updated_at, verified, score, code).where(*conditions, found.any)
        for rank, row in _ranked((await db.execute(query)).all(), lambda row: -row.score):
            points[row.id] += (CODE_FACTOR if row.code else 1.0) / (RANK_OFFSET + rank)
            seen[row.id] = row
            by_words.add(row.id)
    if embedding is not None:
        for rank, row in _ranked(await _nearest(db, conditions, embedding, now), lambda row: row.distance):
            points[row.id] += 1.0 / (RANK_OFFSET + rank)
            seen[row.id] = row
            places[row.id] = (row.start_at, row.end_at)
    hits = [
        Hit(
            entry_id=entry_id,
            score=total * (VERIFIED_FACTOR if seen[entry_id].fresh else 1.0),
            words=entry_id in by_words,
            meaning=entry_id in places,
            passage=places.get(entry_id),
        )
        for entry_id, total in points.items()
    ]
    return sorted(hits, key=lambda hit: (-hit.score, -seen[hit.entry_id].updated_at.timestamp(), str(hit.entry_id)))
