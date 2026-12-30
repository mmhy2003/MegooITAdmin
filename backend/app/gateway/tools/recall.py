"""recall: what the knowledge base knows about a person's message, which the worker asks for before the agent starts.
It answers the profiles of the servers the message is about, then the closest resolutions, strong matches only. A fix
from one server helps its neighbours, so the search covers the servers' groups, or every group the session works in
when no server is named, and always the platform's entries.

A server the session may not work on is left out, not refused: the message is a person's, and may name any. The record
keeps which entries were given and the message's length, never its text."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.gateway.dispatch import CallContext, ToolRefused, ToolResult, ToolSpec
from app.gateway.identity import Identity, open_groups
from app.gateway.tools import kb
from app.gateway.tools.servers import Args, ServerRef, in_open_groups, resolve_server
from app.inventory.models import Server
from app.kb import search, service
from app.kb.models import KbEntry, KbEntryServer, KbFacts
from app.kb.recall import LINKED_FACTOR, MAX_GIVEN, MAX_NAMED, cut, recall_terms, servers_in, strong
from app.kb.schemas import MAX_SERVERS, Version
from app.vault import secret_scan

MAX_MESSAGE = 8000
MAX_ALREADY_GIVEN = 200
EMBEDDED = 2000  # characters of the message the embedding model gets

UNCHECKED = "No person has checked this entry."


class Given(BaseModel):
    """A version of an entry the session was given before."""

    model_config = ConfigDict(extra="forbid")

    entry_id: UUID
    version: Version


class RecallArgs(Args):
    message: Annotated[str, StringConstraints(min_length=1, max_length=MAX_MESSAGE)]
    servers: Annotated[list[ServerRef], Field(max_length=MAX_SERVERS)] = []
    given: Annotated[list[Given], Field(max_length=MAX_ALREADY_GIVEN)] = []

    @model_validator(mode="after")
    def _no_nul(self) -> "RecallArgs":
        kb._refuse_nul(self.message, *self.servers)
        return self


def recorded_recall(sent: dict[str, Any]) -> dict[str, Any]:
    """What is kept of a call as it was sent: the message's length and the servers' names. Takes any arguments, also
    ones the schema refuses."""
    kept: dict[str, Any] = {}
    if isinstance(sent.get("message"), str):
        kept["message_length"] = len(sent["message"])
    if isinstance(sent.get("servers"), list):
        kept["servers"] = [kb._kept_ref(ref) for ref in sent["servers"][:MAX_SERVERS] if isinstance(ref, str)]
    return kept


async def _named_servers(db: AsyncSession, identity: Identity, args: RecallArgs) -> list[Server]:
    """The servers the call names, then those the message names, that the session may work on; each once, at most
    MAX_NAMED."""
    found: dict[UUID, Server] = {}
    for ref in dict.fromkeys(args.servers):
        try:
            server = await resolve_server(db, identity, ref)
        except ToolRefused:
            continue
        found.setdefault(server.id, server)
        if len(found) == MAX_NAMED:
            return list(found.values())
    visible = await db.execute(in_open_groups(select(Server.name, Server.id), identity))
    names = {name: server_id for name, server_id in visible}
    wanted = [server_id for server_id in servers_in(args.message, names) if server_id not in found]
    servers = {server.id: server for server in await db.scalars(select(Server).where(Server.id.in_(wanted)))}
    in_message = [servers[server_id] for server_id in wanted if server_id in servers]
    return [*found.values(), *in_message][:MAX_NAMED]


async def _profiles(db: AsyncSession, identity: Identity, servers: Sequence[Server]) -> list[KbEntry]:
    """The servers' profiles, in the servers' order."""
    scope = search.Scope(groups=open_groups(identity), closed=identity.closed_groups, type="server_profile")
    of_servers = KbEntry.profile_server_id.in_([server.id for server in servers])
    entries = await db.scalars(select(KbEntry).where(*search.conditions(scope), of_servers))
    profiles = {entry.profile_server_id: entry for entry in entries}
    return [profiles[server.id] for server in servers if server.id in profiles]


async def _resolutions(
    db: AsyncSession,
    identity: Identity,
    message: str,
    servers: Sequence[Server],
    given: set[tuple[UUID, int]],
    now: datetime,
    context: CallContext,
) -> list[KbEntry]:
    """The closest resolutions the session was not given yet, best first; at most MAX_GIVEN. A message that says
    nothing to search for finds none and asks no model."""
    text = secret_scan.mask(message)[0].replace(secret_scan.MARKER, " ")
    terms = recall_terms(text, [server.name for server in servers])
    if not terms:
        return []
    await db.commit()  # nothing was written: no transaction stays open while the model works
    embedding, _ = await kb._embedded(context, text[:EMBEDDED])
    groups = frozenset(server.server_group_id for server in servers) if servers else open_groups(identity)
    scope = search.Scope(groups=groups, closed=identity.closed_groups, type="resolution")
    hits = await search.search(db, search.conditions(scope), terms, embedding, now)
    scores = {hit.entry_id: hit.score for hit in hits if strong(hit)}
    linked = select(KbEntryServer.entry_id).where(
        KbEntryServer.entry_id.in_(scores), KbEntryServer.server_id.in_([server.id for server in servers])
    )
    for entry_id in set(await db.scalars(linked)):
        scores[entry_id] *= LINKED_FACTOR
    entries = {entry.id: entry for entry in await db.scalars(select(KbEntry).where(KbEntry.id.in_(scores)))}
    ranked = sorted(scores, key=lambda entry_id: -scores[entry_id])  # equal ones keep the search's order
    best = [entries[entry_id] for entry_id in ranked if entry_id in entries]  # one may be deleted meanwhile
    return [entry for entry in best if (entry.id, entry.current_version) not in given][:MAX_GIVEN]


def _profile_text(facts: KbFacts | None, notes: str) -> str:
    """The facts with their date, then the notes. Empty when the profile has neither."""
    parts = []
    if facts is not None and facts.text.strip():
        parts.append(f"Facts (as of {facts.data_at.astimezone(UTC).date().isoformat()}):\n{facts.text}")
    if notes.strip():
        parts.append(f"Notes:\n{notes}")
    return "\n\n".join(parts)


async def recall(
    db: AsyncSession, identity: Identity, args: RecallArgs, now: datetime, context: CallContext
) -> ToolResult:
    given = {(each.entry_id, each.version) for each in args.given}
    servers = await _named_servers(db, identity, args)
    resolutions = await _resolutions(db, identity, args.message, servers, given, now, context)
    profiles = await _profiles(db, identity, servers)
    profiles = [entry for entry in profiles if (entry.id, entry.current_version) not in given]
    entries = [*profiles, *resolutions]
    bodies = await service.current_bodies(db, entries)
    facts = await service.facts_of(db, [entry.id for entry in profiles])
    found = []
    for out in await service.outs(db, identity.access, entries, now):
        text = bodies[out.id]
        if out.type == "server_profile":
            text = _profile_text(facts.get(out.id), text)
        if not text:
            continue
        found.append(
            {
                "entry_id": str(out.id),
                "version": out.current_version,
                "type": out.type,
                "title": out.title,
                "state": out.state,
                "group": out.group_name,
                "servers": [server.name for server in out.servers],
                "text": cut(text, out.id),
                "note": UNCHECKED if out.state == "unreviewed" else None,
            }
        )
    return ToolResult(
        answer={"entries": found},
        counts={"entries": len(found)},
        server=servers[0] if len(servers) == 1 else None,
        recorded={
            "servers": [server.name for server in servers],
            "given_entries": [{"entry_id": entry["entry_id"], "version": entry["version"]} for entry in found],
        },
    )


RECALL = ToolSpec(
    name="recall",
    description=(
        "Finds what the knowledge base knows about a person's message: the profiles of the servers it is about, and "
        "the closest resolutions. For the platform, before an agent starts."
    ),
    arguments=RecallArgs,
    risk_class=RiskClass.PLATFORM_READ,
    run_in=recall,
    recorded=recorded_recall,
)
