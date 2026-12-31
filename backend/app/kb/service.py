"""The knowledge base's entries (PRD §11): each write is a new version, made by a person, by an agent session on
behalf of its person, or by the platform itself. Every write is redacted and scanned before it is stored, a person's
version is verified by its author, an agent's waits for an Admin and the platform's is neither, and the write's audit
event is recorded in the same transaction. An interaction summary is written by the platform once, and read by the
people who may read its session's chat.

Authors are not rights-checked here: the routes' guards do that for persons, and the gateway's tool for agents
(MITA-59). Nothing here needs an HTTP request, and nothing logs or records a title before redaction, a body or a tag
of a refused save."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, exists, func, or_, select, true, tuple_
from sqlalchemy import delete as delete_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.access.deps import FORBIDDEN, NOT_FOUND
from app.access.permissions import Access, GroupRole
from app.agents.models import AgentSession
from app.audit import Actor, Event, Person, Source, Target, changes, record
from app.audit.search import escape
from app.auth import clock
from app.auth.models import User
from app.inventory.models import Server, ServerGroup
from app.kb import actions, evidence, proof, redaction, search
from app.kb.models import SUMMARY, KbEntry, KbEntryServer, KbFacts, KbVersion, KbWorked
from app.kb.schemas import (
    MAX_SERVERS,
    EntryDetailOut,
    EntryHitOut,
    EntryOut,
    EntryPageOut,
    EntryRef,
    ExcerptPiece,
    FactLine,
    FactsOut,
    ReviewOut,
    ServerRef,
    SessionRef,
    VerificationOut,
    VersionDetailOut,
    VersionOut,
)
from app.kb.stale import facts_out_of_date, is_stale, stale
from app.kb.terms import excerpt, terms_of

PAGE = 100
WRITABLE_TYPES = ("server_profile", "resolution", "runbook")
PLATFORM_NAME = "MegooITAdmin"  # the author's name on what the platform wrote
PROFILE_KEY = "kb_entries_profile_server_id_key"
PROMOTED_KEY = "kb_entries_promoted_from_id_key"


@dataclass(frozen=True)
class PersonAuthor:
    user: User
    access: Access
    source: Source | None  # source_of(request, auth_method="password", mfa=True)


@dataclass(frozen=True)
class AgentAuthor:
    session: AgentSession
    person_name: str


@dataclass(frozen=True)
class PlatformAuthor:
    """The platform, writing from its own records: about an agent session, or about none."""

    session: AgentSession | None = None
    touched_group_ids: tuple[UUID, ...] = ()  # the groups the session worked in


Author = PersonAuthor | AgentAuthor | PlatformAuthor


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


async def create(
    db: AsyncSession,
    author: Author,
    group_id: UUID | None,
    type: str,
    draft: Draft,
    *,
    promoted_from: UUID | None = None,
) -> Saved:
    """A new entry of the group (a platform entry when None) with its version 1. Only the platform writes an
    interaction summary, which has no group and names its session, the session's person and the touched groups. A
    person's runbook may name the resolution it is `promoted_from`, which may be in another group and stays as it
    is."""
    if type not in WRITABLE_TYPES and not isinstance(author, PlatformAuthor):
        raise _type_not_writable()
    if promoted_from is not None:
        await _check_promotable(db, author, promoted_from)
    entry = KbEntry(
        id=uuid4(), server_group_id=group_id, type=type, current_version=0, promoted_from_id=promoted_from
    )
    if type == SUMMARY:
        entry.server_group_id = None
        entry.agent_session_id, entry.reader_user_id = author.session.id, author.session.user_id
        entry.touched_group_ids = list(author.touched_group_ids)
    draft = replace(draft, server_ids=await _links(db, author, entry, draft.server_ids))
    saved, version = await _save(db, author, entry, draft)
    made = _fields(entry, version)
    if promoted_from is not None:
        made["promoted_from"] = str(promoted_from)
    await record(db, _event(actions.KB_ENTRY_CREATED, author, entry, changes({}, made)))
    return saved


async def _check_promotable(db: AsyncSession, person: PersonAuthor, source_id: UUID) -> None:
    """Refuses a runbook from an entry that the person does not manage, that is no resolution, that has a runbook or
    that has not worked often enough. The entry stays locked until the commit, so a second request waits here and then
    finds the first one's runbook."""
    source = await _locked(db, source_id)
    if not can_read(person.access, source):
        raise HTTPException(404, NOT_FOUND)
    if not can_manage(person.access, source.server_group_id):
        raise HTTPException(403, FORBIDDEN)
    if source.type != "resolution":
        raise HTTPException(422, "not_a_resolution")
    if await db.scalar(select(exists().where(KbEntry.promoted_from_id == source.id))):
        raise _already_promoted()
    if (await proof.counts(db, [source.id])).get(source.id, 0) < proof.PROMOTE_AFTER:
        raise HTTPException(409, "not_ready_to_promote")


def _already_promoted() -> HTTPException:
    return HTTPException(409, "already_promoted")


async def change(db: AsyncSession, author: Author, entry_id: UUID, draft: Draft, base_version: int) -> Saved:
    """A new version of the entry, made from its version `base_version`, which must still be the current one."""
    entry = await _locked_writable(db, entry_id)
    if base_version != entry.current_version:
        raise HTTPException(409, "version_conflict")
    draft = replace(draft, server_ids=await _links(db, author, entry, draft.server_ids))
    before = _fields(entry, await db.get(KbVersion, (entry.id, entry.current_version)))
    saved, version = await _save(db, author, entry, draft)
    await record(db, _event(actions.KB_ENTRY_CHANGED, author, entry, changes(before, _fields(entry, version))))
    return saved


async def verify(db: AsyncSession, person: PersonAuthor, entry_id: UUID, version: int) -> KbEntry:
    """The person states that the entry's version `version`, which must still be the current one, is correct. Verify
    again moves the last-verified date and who verified; nothing else changes. An empty version, which only the
    platform writes, has nothing to verify."""
    entry = await _locked_writable(db, entry_id)
    if version != entry.current_version:
        raise HTTPException(409, "version_conflict")
    current = await db.get(KbVersion, (entry.id, version))
    if not current.body:
        raise HTTPException(422, "nothing_written")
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
    entry's current links. The servers stored in the old version are not used, and an empty version is refused."""
    entry = await _locked_writable(db, entry_id)
    if version == entry.current_version or base_version != entry.current_version:
        raise HTTPException(409, "version_conflict")
    old = await db.get(KbVersion, (entry.id, version))
    if old is None:
        raise HTTPException(404, NOT_FOUND)
    if not old.body:
        raise HTTPException(422, "nothing_written")
    links = list(await db.scalars(select(KbEntryServer.server_id).where(KbEntryServer.entry_id == entry.id)))
    # A profile whose server was deleted or moved has no link left, and is restored without one, like any save of it.
    links = await _links(db, person, entry, links)
    draft = Draft(title=old.title, body=old.body, tags=list(old.tags), server_ids=links)
    before = _fields(entry, await db.get(KbVersion, (entry.id, entry.current_version)))
    saved, restored = await _save(db, person, entry, draft, restored_from=version)
    await record(db, _event(actions.KB_ENTRY_RESTORED, person, entry, changes(before, _fields(entry, restored))))
    return saved


async def delete(db: AsyncSession, person: PersonAuthor, entry_id: UUID) -> None:
    """Deletes the entry; its versions and links go with it."""
    await record(db, await remove(db, person, await _locked(db, entry_id)))


async def remove(db: AsyncSession, author: Author, entry: KbEntry) -> Event:
    """Deletes the entry, which the caller has locked, and gives its event for the caller to record last."""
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
    return _event(actions.KB_ENTRY_DELETED, author, entry, changes(before, {}))


async def _locked(db: AsyncSession, entry_id: UUID) -> KbEntry:
    """The entry, locked until the commit. A missing entry answers 404."""
    entry = await db.scalar(select(KbEntry).where(KbEntry.id == entry_id).with_for_update())
    if entry is None:
        raise HTTPException(404, NOT_FOUND)
    return entry


def _type_not_writable() -> HTTPException:
    return HTTPException(422, "type_not_writable")


async def _locked_writable(db: AsyncSession, entry_id: UUID) -> KbEntry:
    """The entry, locked until the commit. An interaction summary answers 422: it stays as the platform wrote it."""
    entry = await _locked(db, entry_id)
    if entry.type not in WRITABLE_TYPES:
        raise _type_not_writable()
    return entry


async def _links(db: AsyncSession, author: Author, entry: KbEntry, ids: list[UUID]) -> list[UUID]:
    """The servers to link, once each in the order sent, checked against the entry's group and type. The platform's
    are not checked against the group: a summary has none, and links the servers of its session. A new server profile
    links one server, which no other entry may have as its profile; a change of a profile links one or none, as a
    profile whose server was moved or deleted is a normal entry of its group."""
    wanted = list(dict.fromkeys(ids))
    if len(wanted) > MAX_SERVERS:
        raise HTTPException(422, "too_many_servers")
    if wanted and not isinstance(author, PlatformAuthor):
        if entry.server_group_id is None:
            raise HTTPException(422, "platform_entry_has_servers")
        query = select(func.count()).where(Server.id.in_(wanted), Server.server_group_id == entry.server_group_id)
        if await db.scalar(query) != len(wanted):
            raise HTTPException(422, "unknown_server")
    if entry.type == "server_profile":
        if len(wanted) > 1 or (not wanted and entry.current_version == 0):
            raise HTTPException(422, "profile_needs_one_server")
        if wanted:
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
    entry's next version and copies it, with its links, to the entry, which stays findable by its facts. A new entry is
    inserted here."""
    mask = not isinstance(author, PersonAuthor)  # only a person can be asked to take a secret out
    try:
        cleaned = await redaction.clean(entry.server_group_id, draft.title, draft.body, draft.tags, mask=mask)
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
    facts = (await facts_of(db, [entry.id])).get(entry.id)
    if facts is not None and facts.server_id not in draft.server_ids:
        facts = None  # of a server this save unlinks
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
    if isinstance(author, PlatformAuthor):
        state = "platform"
        version.author_type, version.author_name = "platform", PLATFORM_NAME
    elif isinstance(author, AgentAuthor):
        state = "unreviewed"
        version.author_type = "agent"
        version.author_user_id = author.session.user_id
        version.agent_session_id = author.session.id
        version.author_name = author.session.profile_name
    else:
        state = "verified"
        version.author_type = "human"
        version.author_user_id = version.verified_by_id = author.user.id
        version.author_name = version.verified_by_name = author.user.name
        version.verified_at = now
        entry.last_verified_at, entry.last_verified_version = now, number

    entry.title, entry.tags = cleaned.title, cleaned.tags
    entry.current_version = number
    entry.state = state
    entry.search = search.vector_of(cleaned.title, cleaned.tags, cleaned.body, "" if facts is None else facts.text)
    entry.updated_at = now
    if entry.type == "server_profile":
        entry.profile_server_id = draft.server_ids[0] if draft.server_ids else None
    if number == 1:
        entry.created_at = now
        db.add(entry)
    await _flush_unique(db, entry)
    db.add(version)
    await db.execute(delete_rows(KbEntryServer).where(KbEntryServer.entry_id == entry.id))
    db.add_all(KbEntryServer(entry_id=entry.id, server_id=server_id) for server_id in draft.server_ids)
    await db.flush()
    return Saved(entry=entry, markers=cleaned.markers), version


async def _flush_unique(db: AsyncSession, entry: KbEntry) -> None:
    """Flushes the entry. One saved by a request that won the race past the check answers 409: a profile of the same
    server with that entry's ID, or a runbook from the same resolution."""
    try:
        await db.flush()
    except IntegrityError as e:
        if f'"{PROMOTED_KEY}"' in str(e.orig):
            await db.rollback()
            raise _already_promoted() from None
        if f'"{PROFILE_KEY}"' not in str(e.orig):
            raise
        server_id = entry.profile_server_id
        await db.rollback()
        existing = await db.scalar(select(KbEntry.id).where(KbEntry.profile_server_id == server_id))
        raise _profile_exists(existing) from None


def can_read(access: Access, entry: KbEntry) -> bool:
    """Everyone signed in reads a platform entry; a group's entry is read by those who see the group. An interaction
    summary is read as its session's chat: by the session's person, Owners and Auditors. The same rule as
    _readable()."""
    if entry.type == SUMMARY:
        return access.platform_role is not None or entry.reader_user_id == access.user_id
    return entry.server_group_id is None or access.sees(entry.server_group_id)


def can_manage(access: Access, group_id: UUID | None) -> bool:
    """An Owner manages a platform entry; a group's entry is managed by an Owner and the group's Admins."""
    return access.is_owner if group_id is None else access.manages(group_id)


@dataclass(frozen=True)
class EntryFilters:
    q: str | None = None  # its words in the title, a tag or the body, or all of it part of the title or a tag
    type: str | None = None
    state: str | None = None  # verified (stale ones too), unreviewed or stale
    group: UUID | None = None
    server: UUID | None = None
    tag: str | None = None


def _readable(access: Access) -> ColumnElement[bool]:
    """The entries the person reads: every one when they see every group, else platform entries, their groups' and
    the summaries of their own sessions. The same rule as can_read()."""
    visible = access.visible_group_ids()
    if visible is None:
        return true()
    return or_(
        and_(KbEntry.type != SUMMARY, or_(KbEntry.server_group_id.is_(None), KbEntry.server_group_id.in_(visible))),
        and_(KbEntry.type == SUMMARY, KbEntry.reader_user_id == access.user_id),
    )


def _named(q: str) -> ColumnElement[bool]:
    """The entries with `q` as a part of the title or of a tag, without regard to case."""
    pattern = f"%{escape(q)}%"
    tag = func.unnest(KbEntry.tags).column_valued("tag")
    return or_(KbEntry.title.ilike(pattern, escape="\\"), exists(select(tag).where(tag.ilike(pattern, escape="\\"))))


def _filtered(filters: EntryFilters, now: datetime) -> list[ColumnElement[bool]]:
    """The filters but the text, which list_entries needs apart."""
    conditions: list[ColumnElement[bool]] = []
    if filters.type is not None:
        conditions.append(KbEntry.type == filters.type)
    if filters.state == "stale":
        conditions.append(stale(now))
    elif filters.state is not None:
        conditions.append(KbEntry.state == filters.state)
    if filters.group is not None:
        conditions.append(KbEntry.server_group_id == filters.group)
    if filters.server is not None:
        linked = select(KbEntryServer.entry_id).where(KbEntryServer.server_id == filters.server)
        conditions.append(KbEntry.id.in_(linked))
    if filters.tag is not None:
        conditions.append(KbEntry.tags.contains([filters.tag.strip().lower()]))
    return conditions


async def list_entries(db: AsyncSession, access: Access, filters: EntryFilters, page: int) -> EntryPageOut:
    """One page of the entries the person reads that match the filters: newest updated first, or with a text the best
    match first. The text is found when each of its words is in the entry, or all of it is part of the title or a
    tag."""
    now = clock.now()
    conditions = [_readable(access), *_filtered(filters, now)]
    order = [KbEntry.updated_at.desc(), KbEntry.id]
    text = (filters.q or "").strip()
    asked = terms_of(text)
    if asked:
        found = await search.keywords(db, conditions, asked)
        conditions.append(or_(found.every, _named(text)))
        order.insert(0, found.score.desc())
    elif text:
        conditions.append(_named(text))
    query = select(KbEntry).where(*conditions).order_by(*order).limit(PAGE + 1).offset((page - 1) * PAGE)
    entries = list(await db.scalars(query))
    items = await outs(db, access, entries[:PAGE], now)
    if not text:
        hits = [EntryHitOut(**item.model_dump()) for item in items]
    else:
        bodies = await current_bodies(db, entries[:PAGE])
        # In a thread: a page of long bodies takes seconds, and other requests are answered meanwhile.
        cuts = await asyncio.to_thread(lambda: [excerpt(bodies[item.id], asked) for item in items])
        hits = [
            EntryHitOut(**item.model_dump(), excerpt=[ExcerptPiece(text=p.text, match=p.match) for p in cut])
            for item, cut in zip(items, cuts, strict=True)
        ]
    return EntryPageOut(items=hits, has_more=len(entries) > PAGE)


async def current_bodies(db: AsyncSession, entries: Sequence[KbEntry]) -> dict[UUID, str]:
    """The entries' current bodies by entry ID."""
    if not entries:
        return {}
    wanted = [(entry.id, entry.current_version) for entry in entries]
    query = select(KbVersion.entry_id, KbVersion.body).where(tuple_(KbVersion.entry_id, KbVersion.number).in_(wanted))
    return {entry_id: body for entry_id, body in await db.execute(query)}


def has_notes() -> ColumnElement[bool]:
    """The entries whose current version has a body. A server profile the platform made has none until someone writes
    its notes."""
    return exists().where(
        KbVersion.entry_id == KbEntry.id, KbVersion.number == KbEntry.current_version, KbVersion.body != ""
    )


async def facts_of(db: AsyncSession, entry_ids: Sequence[UUID]) -> dict[UUID, KbFacts]:
    """The facts stored with the server profiles that have some, by entry ID. They may be of a server that the entry
    was about before: current_facts() leaves those out."""
    if not entry_ids:
        return {}
    return {facts.entry_id: facts for facts in await db.scalars(select(KbFacts).where(KbFacts.entry_id.in_(entry_ids)))}


async def current_facts(db: AsyncSession, entries: Sequence[KbEntry]) -> dict[UUID, KbFacts]:
    """The facts of the servers the entries are profiles of now, by entry ID."""
    stored = await facts_of(db, [entry.id for entry in entries])
    about = {entry.id: entry.profile_server_id for entry in entries}
    return {entry_id: facts for entry_id, facts in stored.items() if facts.server_id == about[entry_id]}


async def review_queue(db: AsyncSession, access: Access) -> ReviewOut:
    """The unreviewed entries (newest first), the stale ones (oldest verification first) and the resolutions ready to
    be promoted (the most often worked first) of the groups the person manages, and platform entries for an Owner.
    Interaction summaries never wait here."""
    if access.is_owner:
        managed: ColumnElement[bool] = true()
    else:
        groups = [group_id for group_id, grant in access.groups.items() if grant.role == GroupRole.ADMIN]
        if not groups:
            return ReviewOut(unreviewed=[], stale=[], ready_to_promote=[])
        managed = KbEntry.server_group_id.in_(groups)
    now = clock.now()
    queued = select(KbEntry).where(managed, KbEntry.type != SUMMARY)
    unreviewed = await db.scalars(
        queued.where(KbEntry.state == "unreviewed").order_by(KbEntry.updated_at.desc(), KbEntry.id)
    )
    outdated = await db.scalars(queued.where(stale(now)).order_by(KbEntry.last_verified_at, KbEntry.id))
    times = func.count().label("times")
    often = (
        select(KbWorked.entry_id, times).group_by(KbWorked.entry_id).having(times >= proof.PROMOTE_AFTER).subquery()
    )
    made = aliased(KbEntry)
    ready = await db.scalars(
        queued.join(often, often.c.entry_id == KbEntry.id)
        .where(KbEntry.type == "resolution", ~exists().where(made.promoted_from_id == KbEntry.id))
        .order_by(often.c.times.desc(), KbEntry.updated_at.desc(), KbEntry.id)
    )
    return ReviewOut(
        unreviewed=await outs(db, access, list(unreviewed), now),
        stale=await outs(db, access, list(outdated), now),
        ready_to_promote=await outs(db, access, list(ready), now),
    )


async def read_entry(db: AsyncSession, access: Access, entry_id: UUID) -> EntryDetailOut:
    """The entry with its current body, a profile's facts, the proof behind a resolution, a summary's session, and the
    resolution or runbook it is linked to by a promotion. One the person may not read answers 404, as a missing one."""
    entry = await _readable_entry(db, access, entry_id)
    now = clock.now()
    [out] = await outs(db, access, [entry], now)
    current = await db.get(KbVersion, (entry.id, entry.current_version))
    facts = (await current_facts(db, [entry])).get(entry.id)
    shown = None if facts is None else _facts_out(facts, now)
    session = None if entry.agent_session_id is None else await db.get(AgentSession, entry.agent_session_id)
    source = None if entry.promoted_from_id is None else await db.get(KbEntry, entry.promoted_from_id)
    made = await db.scalar(select(KbEntry).where(KbEntry.promoted_from_id == entry.id))
    return EntryDetailOut(
        **out.model_dump(),
        body=current.body,
        facts=shown,
        worked=await proof.worked(db, access, entry.id),
        commands=await proof.commands(db, access, entry.id),
        agent_session=None
        if session is None
        else SessionRef(id=session.id, title=session.title, ended_at=session.ended_at),
        promoted_from=_ref(access, source),
        promoted_to=_ref(access, made),
    )


def _ref(access: Access, entry: KbEntry | None) -> EntryRef | None:
    """The link to another entry, when there is one that the person may read."""
    return None if entry is None or not can_read(access, entry) else EntryRef(id=entry.id, title=entry.title)


def _facts_out(facts: KbFacts, now: datetime) -> FactsOut:
    return FactsOut(
        lines=[FactLine(label=label, value=value) for label, value in facts.data["lines"]],
        at=facts.data_at,
        refreshed_at=facts.refreshed_at,
        out_of_date=facts_out_of_date(facts.data_at, now),
    )


async def list_versions(db: AsyncSession, access: Access, entry_id: UUID) -> list[VersionOut]:
    """The entry's versions, newest first."""
    entry = await _readable_entry(db, access, entry_id)
    versions = list(
        await db.scalars(select(KbVersion).where(KbVersion.entry_id == entry.id).order_by(KbVersion.number.desc()))
    )
    existing = await _existing_servers(db, versions)
    return [VersionOut(**_version_fields(version, existing)) for version in versions]


async def read_version(db: AsyncSession, access: Access, entry_id: UUID, number: int) -> VersionDetailOut:
    """One version of the entry, with its body."""
    entry = await _readable_entry(db, access, entry_id)
    version = await db.get(KbVersion, (entry.id, number))
    if version is None:
        raise HTTPException(404, NOT_FOUND)
    existing = await _existing_servers(db, [version])
    return VersionDetailOut(**_version_fields(version, existing), body=version.body)


async def _readable_entry(db: AsyncSession, access: Access, entry_id: UUID) -> KbEntry:
    entry = await db.get(KbEntry, entry_id)
    if entry is None or not can_read(access, entry):
        raise HTTPException(404, NOT_FOUND)
    return entry


async def _existing_servers(db: AsyncSession, versions: list[KbVersion]) -> set[str]:
    """The IDs, as stored in the versions, of their servers that still exist."""
    ids = {server["id"] for version in versions for server in version.servers}
    if not ids:
        return set()
    return {str(server_id) for server_id in await db.scalars(select(Server.id).where(Server.id.in_(ids)))}


def _version_fields(version: KbVersion, existing: set[str]) -> dict[str, Any]:
    """A version's answer without its body. A server deleted since keeps its name and has no ID to link to."""
    servers = [ServerRef(id=s["id"] if s["id"] in existing else None, name=s["name"]) for s in version.servers]
    return {
        "number": version.number,
        "title": version.title,
        "tags": list(version.tags),
        "servers": servers,
        "author_type": version.author_type,
        "author_name": version.author_name,
        "created_at": version.created_at,
        "redacted": version.redacted,
        "masked": version.masked,
        "restored_from": version.restored_from,
        "verified_at": version.verified_at,
        "verified_by_name": version.verified_by_name,
    }


async def outs(db: AsyncSession, access: Access, entries: list[KbEntry], now: datetime) -> list[EntryOut]:
    """The entries' answers, in their order, with what each needs read in five queries for them all."""
    if not entries:
        return []
    ids = [entry.id for entry in entries]
    group_ids = {entry.server_group_id for entry in entries} - {None}
    groups = dict(
        (await db.execute(select(ServerGroup.id, ServerGroup.name).where(ServerGroup.id.in_(group_ids)))).all()
    )
    wanted = {(entry.id, entry.current_version) for entry in entries} | {
        (entry.id, entry.last_verified_version) for entry in entries if entry.last_verified_version is not None
    }
    query = select(KbVersion).where(tuple_(KbVersion.entry_id, KbVersion.number).in_(wanted))
    versions = {(version.entry_id, version.number): version for version in await db.scalars(query)}
    servers: dict[UUID, list[ServerRef]] = {entry_id: [] for entry_id in ids}
    linked = await db.execute(
        select(KbEntryServer.entry_id, Server.id, Server.name)
        .join(Server, Server.id == KbEntryServer.server_id)
        .where(KbEntryServer.entry_id.in_(ids))
        .order_by(func.lower(Server.name), Server.id)
    )
    for entry_id, server_id, name in linked:
        servers[entry_id].append(ServerRef(id=server_id, name=name))
    facts = await current_facts(db, entries)
    worked = await proof.counts(db, ids)
    return [
        _out(
            entry,
            groups.get(entry.server_group_id),
            servers[entry.id],
            versions[(entry.id, entry.current_version)],
            versions.get((entry.id, entry.last_verified_version)),
            facts.get(entry.id),
            worked.get(entry.id, 0),
            access,
            now,
        )
        for entry in entries
    ]


def _out(
    entry: KbEntry,
    group_name: str | None,
    servers: list[ServerRef],
    author_version: KbVersion,
    verified_version: KbVersion | None,
    facts: KbFacts | None,
    worked_count: int,
    access: Access,
    now: datetime,
) -> EntryOut:
    """An entry's answer: its author and counts are its current version's, its last verification names who verified
    the version `last_verified_version`."""
    last_verified = None
    if entry.last_verified_at is not None:
        last_verified = VerificationOut(
            at=entry.last_verified_at,
            by_name=None if verified_version is None else verified_version.verified_by_name,
            version=entry.last_verified_version,
        )
    return EntryOut(
        id=entry.id,
        group_id=entry.server_group_id,
        group_name=group_name,
        type=entry.type,
        title=entry.title,
        tags=list(entry.tags),
        servers=servers,
        state=entry.state,
        stale=is_stale(entry, now),
        facts_out_of_date=facts is not None and facts_out_of_date(facts.data_at, now),
        worked_count=worked_count,
        last_verified=last_verified,
        current_version=entry.current_version,
        author_type=author_version.author_type,
        author_name=author_version.author_name,
        redacted=author_version.redacted,
        masked=author_version.masked,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
        can_manage=can_manage(access, entry.server_group_id),
    )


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
    if session is not None:
        context["agent_session_id"] = str(session.id)
    if isinstance(author, PlatformAuthor):
        return Event(action=action, actor=Actor.system("backend"), target=target, context=context, change=change)
    return Event(
        action=action,
        actor=Actor.agent(session.id, session.profile_name, session.model or ""),
        on_behalf_of=Person(id=str(session.user_id), name=author.person_name),
        target=target,
        context=context,
        change=change,
    )
