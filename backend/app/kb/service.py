"""The knowledge base's entries (PRD §11): each write is a new version, made by a person or by an agent session on
behalf of its person. Every write is redacted and scanned before it is stored, a person's version is verified by its
author and an agent's waits for an Admin, and the write's audit event is recorded in the same transaction.

Authors are not rights-checked here: the routes' guards do that for persons, and the gateway's tool for agents
(MITA-59). Nothing here needs an HTTP request, and nothing logs or records a title before redaction, a body or a tag
of a refused save."""

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete as delete_rows
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import NOT_FOUND
from app.access.permissions import Access
from app.agents.models import AgentSession
from app.audit import Actor, Event, Person, Source, Target, changes, record
from app.auth import clock
from app.auth.models import User
from app.inventory.models import Server, ServerGroup
from app.kb import actions, evidence, redaction
from app.kb.models import KbEntry, KbEntryServer, KbVersion
from app.kb.schemas import MAX_SERVERS

STALE_AFTER = timedelta(days=180)
WRITABLE_TYPES = ("server_profile", "resolution", "runbook")
PROFILE_KEY = "kb_entries_profile_server_id_key"


@dataclass(frozen=True)
class PersonAuthor:
    user: User
    access: Access
    source: Source | None  # source_of(request, auth_method="password", mfa=True)


@dataclass(frozen=True)
class AgentAuthor:
    session: AgentSession
    person_name: str


Author = PersonAuthor | AgentAuthor


@dataclass(frozen=True)
class Draft:
    title: str
    body: str
    tags: list[str]
    server_ids: list[UUID]


@dataclass(frozen=True)
class Saved:
    entry: KbEntry
    markers: list[str]  # the names of the [REDACTED:NAME] markers the save wrote


async def create(db: AsyncSession, author: Author, group_id: UUID | None, type: str, draft: Draft) -> Saved:
    """A new entry of the group (a platform entry when None) with its version 1."""
    if isinstance(author, PersonAuthor) and type not in WRITABLE_TYPES:
        raise HTTPException(422, "type_not_writable")
    entry = KbEntry(id=uuid4(), server_group_id=group_id, type=type, current_version=0)
    draft = replace(draft, server_ids=await _links(db, entry, draft.server_ids))
    saved, version = await _save(db, author, entry, draft)
    await record(db, _event(actions.KB_ENTRY_CREATED, author, entry, changes({}, _fields(entry, version))))
    return saved


async def change(db: AsyncSession, author: Author, entry_id: UUID, draft: Draft, base_version: int) -> Saved:
    """A new version of the entry, made from its version `base_version`, which must still be the current one."""
    entry = await _locked(db, entry_id)
    if base_version != entry.current_version:
        raise HTTPException(409, "version_conflict")
    draft = replace(draft, server_ids=await _links(db, entry, draft.server_ids))
    before = _fields(entry, await db.get(KbVersion, (entry.id, entry.current_version)))
    saved, version = await _save(db, author, entry, draft)
    await record(db, _event(actions.KB_ENTRY_CHANGED, author, entry, changes(before, _fields(entry, version))))
    return saved


async def verify(db: AsyncSession, person: PersonAuthor, entry_id: UUID, version: int) -> KbEntry:
    """The person states that the entry's version `version`, which must still be the current one, is correct. Verify
    again moves the last-verified date and who verified; nothing else changes."""
    entry = await _locked(db, entry_id)
    if version != entry.current_version:
        raise HTTPException(409, "version_conflict")
    current = await db.get(KbVersion, (entry.id, version))
    now = clock.now()
    before = entry.last_verified_at
    # Only the verified_* columns: the API role may update no other column of a version.
    current.verified_at, current.verified_by_id, current.verified_by_name = now, person.user.id, person.user.name
    entry.state = "verified"
    entry.last_verified_at, entry.last_verified_version = now, version
    await db.flush()
    dates = {"before": None if before is None else before.isoformat(), "after": now.isoformat()}
    await record(db, _event(actions.KB_ENTRY_VERIFIED, person, entry, {"version": version, "last_verified_at": dates}))
    return entry


async def restore(db: AsyncSession, person: PersonAuthor, entry_id: UUID, version: int, base_version: int) -> Saved:
    """A new version with the title, body and tags of the entry's version `version`, saved as the person's own with the
    entry's current links. The servers stored in the old version are not used."""
    entry = await _locked(db, entry_id)
    if version == entry.current_version or base_version != entry.current_version:
        raise HTTPException(409, "version_conflict")
    old = await db.get(KbVersion, (entry.id, version))
    if old is None:
        raise HTTPException(404, NOT_FOUND)
    links = list(await db.scalars(select(KbEntryServer.server_id).where(KbEntryServer.entry_id == entry.id)))
    # A profile whose server was deleted or moved has no link left, and is refused like any save of it.
    links = await _links(db, entry, links)
    draft = Draft(title=old.title, body=old.body, tags=list(old.tags), server_ids=links)
    before = _fields(entry, await db.get(KbVersion, (entry.id, entry.current_version)))
    saved, restored = await _save(db, person, entry, draft, restored_from=version)
    await record(db, _event(actions.KB_ENTRY_RESTORED, person, entry, changes(before, _fields(entry, restored))))
    return saved


async def delete(db: AsyncSession, person: PersonAuthor, entry_id: UUID) -> None:
    """Deletes the entry; its versions and links go with it."""
    entry = await _locked(db, entry_id)
    servers = await db.scalars(
        select(Server.name)
        .join(KbEntryServer, KbEntryServer.server_id == Server.id)
        .where(KbEntryServer.entry_id == entry.id)
        .order_by(func.lower(Server.name))
    )
    group = None if entry.server_group_id is None else await db.get(ServerGroup, entry.server_group_id)
    versions = await db.scalar(select(func.count()).select_from(KbVersion).where(KbVersion.entry_id == entry.id))
    before = {
        "title": entry.title,
        "type": entry.type,
        "group": None if group is None else group.name,
        "servers": list(servers),
        "versions": versions,
    }
    await db.delete(entry)
    await db.flush()
    await record(db, _event(actions.KB_ENTRY_DELETED, person, entry, changes(before, {})))


async def _locked(db: AsyncSession, entry_id: UUID) -> KbEntry:
    """The entry, locked until the commit. A missing entry answers 404."""
    entry = await db.scalar(select(KbEntry).where(KbEntry.id == entry_id).with_for_update())
    if entry is None:
        raise HTTPException(404, NOT_FOUND)
    return entry


async def _links(db: AsyncSession, entry: KbEntry, ids: list[UUID]) -> list[UUID]:
    """The servers to link, once each in the order sent, checked against the entry's group and type. A server profile
    links one server, which no other entry may have as its profile."""
    wanted = list(dict.fromkeys(ids))
    if len(wanted) > MAX_SERVERS:
        raise HTTPException(422, "too_many_servers")
    if wanted and entry.server_group_id is None:
        raise HTTPException(422, "platform_entry_has_servers")
    if wanted:
        query = select(func.count()).where(Server.id.in_(wanted), Server.server_group_id == entry.server_group_id)
        if await db.scalar(query) != len(wanted):
            raise HTTPException(422, "unknown_server")
    if entry.type == "server_profile":
        if len(wanted) != 1:
            raise HTTPException(422, "profile_needs_one_server")
        await _profile_free(db, entry, wanted[0])
    return wanted


async def _profile_free(db: AsyncSession, entry: KbEntry, server_id: UUID) -> None:
    query = select(KbEntry.id).where(KbEntry.profile_server_id == server_id, KbEntry.id != entry.id)
    existing = await db.scalar(query)
    if existing is not None:
        raise _profile_exists(existing)


def _profile_exists(entry_id: UUID) -> HTTPException:
    return HTTPException(409, {"reason": "profile_exists", "entry_id": str(entry_id)})


async def _save(
    db: AsyncSession, author: Author, entry: KbEntry, draft: Draft, *, restored_from: int | None = None
) -> tuple[Saved, KbVersion]:
    """Redacts and scans the draft (its links already checked), refuses an unclosed evidence fence, then stores the
    entry's next version and copies it, with its links, to the entry. A new entry is inserted here."""
    is_agent = isinstance(author, AgentAuthor)
    try:
        cleaned = await redaction.clean(entry.server_group_id, draft.title, draft.body, draft.tags, mask=is_agent)
    except redaction.SecretLike as refused:
        findings = [{"field": p.field, "kind": p.kind, "start": p.start, "end": p.end} for p in refused.places]
        detail = {"reason": "secret_like", "title": refused.title, "body": refused.body, "findings": findings}
        raise HTTPException(422, detail) from None
    if evidence.unclosed(cleaned.body):
        raise HTTPException(422, "evidence_unclosed")

    now = clock.now()
    servers = (
        await db.execute(
            select(Server.id, Server.name).where(Server.id.in_(draft.server_ids)).order_by(func.lower(Server.name))
        )
    ).all()
    number = entry.current_version + 1
    version = KbVersion(
        entry_id=entry.id,
        number=number,
        title=cleaned.title,
        body=cleaned.body,
        tags=cleaned.tags,
        servers=[{"id": str(server.id), "name": server.name} for server in servers],
        redacted=cleaned.redacted,
        masked=cleaned.masked,
        restored_from=restored_from,
        created_at=now,
    )
    if is_agent:
        version.author_type = "agent"
        version.author_user_id = author.session.user_id
        version.agent_session_id = author.session.id
        version.author_name = author.session.profile_name
    else:
        version.author_type = "human"
        version.author_user_id = version.verified_by_id = author.user.id
        version.author_name = version.verified_by_name = author.user.name
        version.verified_at = now
        entry.last_verified_at, entry.last_verified_version = now, number

    entry.title, entry.tags = cleaned.title, cleaned.tags
    entry.current_version = number
    entry.state = "unreviewed" if is_agent else "verified"
    entry.embedding = None
    entry.updated_at = now
    if entry.type == "server_profile":
        entry.profile_server_id = draft.server_ids[0]
    if number == 1:
        entry.created_at = now
        db.add(entry)
    await _flush_profile(db, entry)
    db.add(version)
    await db.execute(delete_rows(KbEntryServer).where(KbEntryServer.entry_id == entry.id))
    db.add_all(KbEntryServer(entry_id=entry.id, server_id=server_id) for server_id in draft.server_ids)
    await db.flush()
    return Saved(entry=entry, markers=cleaned.markers), version


async def _flush_profile(db: AsyncSession, entry: KbEntry) -> None:
    """Flushes the entry. A profile of the same server saved by a request that won the race past the check answers
    409 with that entry's ID."""
    try:
        await db.flush()
    except IntegrityError as e:
        if f'"{PROFILE_KEY}"' not in str(e.orig):
            raise
        server_id = entry.profile_server_id
        await db.rollback()
        existing = await db.scalar(select(KbEntry.id).where(KbEntry.profile_server_id == server_id))
        raise _profile_exists(existing) from None


def _fields(entry: KbEntry, version: KbVersion) -> dict[str, Any]:
    """What a write's event compares of a version. Never the body, only its length."""
    return {
        "type": entry.type,
        "title": version.title,
        "tags": list(version.tags),
        "servers": [server["name"] for server in version.servers],
        "version": version.number,
        "body_length": len(version.body),
        "redacted": version.redacted,
        "masked": version.masked,
        "verified": version.verified_at is not None,
    }


def _event(action: str, author: Author, entry: KbEntry, change: dict[str, Any] | None) -> Event:
    context = {} if entry.server_group_id is None else {"server_group_id": str(entry.server_group_id)}
    target = Target(type="kb_entry", id=str(entry.id), name=entry.title)
    if isinstance(author, PersonAuthor):
        actor = Actor.human(author.user.id, author.user.name)
        return Event(action=action, actor=actor, target=target, context=context, source=author.source, change=change)
    session = author.session
    return Event(
        action=action,
        actor=Actor.agent(session.id, session.profile_name, session.model or ""),
        on_behalf_of=Person(id=str(session.user_id), name=author.person_name),
        target=target,
        context=context | {"agent_session_id": str(session.id)},
        change=change,
    )
