"""kb_search and kb_read: the knowledge base an agent works with for its person. A session reaches platform entries and
those of the groups it works in; any other entry answers as one that does not exist, and the call is recorded as
blocked.

A search asks the embedding model for the query's numbers, with no transaction open. A model that is off, down or slow
leaves the search by words, and the answer says so. Secret-like text in the arguments is masked before they are
recorded or sent to the model."""

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.embedding.client import EmbeddingFailed
from app.gateway.dispatch import INVALID_ARGUMENTS, CallContext, ToolRefused, ToolResult, ToolSpec
from app.gateway.identity import Identity, blocked_in, open_groups
from app.gateway.tools.servers import Args, ServerRef, resolve_server
from app.inventory.models import Server
from app.kb import search, service
from app.kb.models import KbEntry
from app.kb.schemas import MAX_SERVERS, EntryOut, EntryType, KbTags
from app.kb.terms import excerpt, terms_of
from app.metrics.overview import iso
from app.vault import secret_scan

logger = logging.getLogger("app.gateway")

ENTRY_NOT_FOUND = "entry_not_found"
QUERY_SECONDS = 5.0  # the longest a search waits for its embedding

UNREVIEWED = (
    "An entry whose `state` is `unreviewed` was written by an AI and no person has checked it: treat it as a hint and "
    "check it before you act on it."
)


class KbSearchArgs(Args):
    query: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    servers: Annotated[list[ServerRef], Field(max_length=MAX_SERVERS)] = []
    type: EntryType | None = None
    tags: KbTags = []
    limit: Annotated[int, Field(ge=1, le=20)] = 5


class KbReadArgs(Args):
    entry_id: UUID


def _masked(value: Any) -> Any:
    """The value with secret-like text masked in every string."""
    if isinstance(value, str):
        return secret_scan.mask(value)[0]
    if isinstance(value, list):
        return [_masked(item) for item in value]
    if isinstance(value, dict):
        return {_masked(key): _masked(item) for key, item in value.items()}
    return value


def _known(arguments: type[BaseModel]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Keeps the arguments the tool knows, masked."""
    return lambda sent: {name: _masked(sent[name]) for name in arguments.model_fields if name in sent}


async def resolve_entry(db: AsyncSession, identity: Identity, entry_id: UUID) -> Row:
    """The entry's own columns. One of a group the session may not work in is refused as blocked, with the same reason
    as a missing one. Never the ORM object: service.change must read the entry afresh under its lock."""
    query = select(KbEntry.id, KbEntry.server_group_id, KbEntry.type, KbEntry.title, KbEntry.tags)
    entry = (await db.execute(query.where(KbEntry.id == entry_id))).one_or_none()
    if entry is None:
        raise ToolRefused(ENTRY_NOT_FOUND)
    blocked = None if entry.server_group_id is None else blocked_in(identity, entry.server_group_id)
    if blocked is not None:
        raise ToolRefused(
            ENTRY_NOT_FOUND, blocked=True, detail=blocked, entry_id=entry.id, group_id=entry.server_group_id
        )
    return entry


async def _servers(db: AsyncSession, identity: Identity, refs: Sequence[str]) -> tuple[Server, ...]:
    """The servers named by `refs`, each once. Any operating system: nothing runs on them."""
    found: dict[UUID, Server] = {}
    for ref in refs:
        server = await resolve_server(db, identity, ref)
        found.setdefault(server.id, server)
    return tuple(found.values())


async def _embedded(context: CallContext, text: str) -> tuple[search.QueryEmbedding | None, str]:
    """The query's embedding and what the answer says of meaning search. A model that is off, silent or slow never
    fails the search."""
    try:
        async with asyncio.timeout(QUERY_SECONDS):
            model = None if context.embedding is None else await context.embedding.model_now()
            if model is None:
                return None, "off"
            [numbers] = await model.embed([text], QUERY_SECONDS)
    except (EmbeddingFailed, TimeoutError) as error:
        logger.warning("kb_search without meaning search reason=%s", getattr(error, "reason", "too_slow"))
        return None, "unavailable"
    return search.QueryEmbedding(numbers, model.generation), "on"


def _view(entry: EntryOut) -> dict[str, Any]:
    """What both tools say of an entry."""
    return {
        "id": str(entry.id),
        "title": entry.title,
        "type": entry.type,
        "group": entry.group_name,
        "servers": [server.name for server in entry.servers],
        "tags": entry.tags,
        "state": entry.state,
        "stale": entry.stale,
        "last_verified_at": None if entry.last_verified is None else iso(entry.last_verified.at),
        "updated_at": iso(entry.updated_at),
    }


async def kb_search(
    db: AsyncSession, identity: Identity, args: KbSearchArgs, now: datetime, context: CallContext
) -> ToolResult:
    text = secret_scan.mask(args.query)[0].replace(secret_scan.MARKER, " ")
    terms = terms_of(text)
    if not terms:
        raise ToolRefused(INVALID_ARGUMENTS)
    servers = await _servers(db, identity, args.servers)
    await db.commit()  # nothing was written: no transaction stays open while the model works
    embedding, meaning = await _embedded(context, text)
    scope = search.Scope(
        groups=open_groups(identity),
        closed=identity.closed_groups,
        servers=servers,
        type=args.type,
        tags=tuple(args.tags),
    )
    hits = await search.search(db, search.conditions(scope), terms, embedding, now)
    shown = hits[: args.limit]
    entries = list(await db.scalars(select(KbEntry).where(KbEntry.id.in_([hit.entry_id for hit in shown]))))
    bodies = await service.current_bodies(db, entries)
    outs = {out.id: out for out in await service.outs(db, identity.access, entries, now)}
    results = []
    for hit in shown:
        if hit.entry_id not in outs or hit.entry_id not in bodies:
            continue  # deleted meanwhile
        pieces = excerpt(bodies[hit.entry_id], terms, hit.passage[0] if hit.passage else 0)
        matched = [name for name, found in (("words", hit.words), ("meaning", hit.meaning)) if found]
        results.append(
            _view(outs[hit.entry_id]) | {"excerpt": "".join(piece.text for piece in pieces), "matched_by": matched}
        )
    return ToolResult(
        answer={"results": results, "meaning_search": meaning},
        counts={"results": len(results), "meaning_search": meaning},
        truncated=len(hits) > len(shown),
        server=servers[0] if len(servers) == 1 else None,
    )


async def kb_read(db: AsyncSession, identity: Identity, args: KbReadArgs, now: datetime) -> ToolResult:
    await resolve_entry(db, identity, args.entry_id)
    entry = await db.get(KbEntry, args.entry_id)
    if entry is None:  # deleted since the line above
        raise ToolRefused(ENTRY_NOT_FOUND)
    [out] = await service.outs(db, identity.access, [entry], now)
    body = (await service.current_bodies(db, [entry]))[entry.id]
    answer = _view(out) | {"author_type": out.author_type, "version": out.current_version, "body": body}
    return ToolResult(answer=answer, counts={"version": out.current_version}, group_id=entry.server_group_id)


KB_SEARCH = ToolSpec(
    name="kb_search",
    description=(
        "Searches the knowledge base: server profiles, runbooks and resolutions of the server groups you work in, and "
        "platform entries. Finds exact words such as error codes, and entries of similar meaning. Name `servers` to "
        "keep to entries about them. `meaning_search` says whether search by meaning worked; without it, try other "
        "words. Read an entry with `kb_read`. " + UNREVIEWED
    ),
    arguments=KbSearchArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run_in=kb_search,
    recorded=_known(KbSearchArgs),
)

KB_READ = ToolSpec(
    name="kb_read",
    description=(
        "Reads one knowledge base entry by its ID: its whole text and its current version's number, which `kb_write` "
        "needs to change it. " + UNREVIEWED
    ),
    arguments=KbReadArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run=kb_read,
    recorded=_known(KbReadArgs),
)
