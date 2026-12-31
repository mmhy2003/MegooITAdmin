"""The servers' facts: every monitored Linux server has a server profile, whose facts the platform keeps fresh from
the collector's stored checks. A loop looks for servers whose facts are old. It gives a server without a profile one
with empty notes, and never changes an entry's notes, version, state or date. A server that moves to another group or is
deleted leaves its profile without the facts.

Facts are what a server told, so they are redacted against the group's secrets, and their secret-like text masked,
before they are stored. The vault door is asked only when they changed. While it does not answer, nothing is stored and
the servers wait for the next pass. Nothing here logs a fact, and no event holds more than the labels that changed."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, and_, delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import Actor, AuditChainBusy, Event, Target, record
from app.checks.models import Container, ServerCheck
from app.core.db import SessionLocal
from app.inventory.models import Server, ServerStatus
from app.kb import loops, search, service
from app.kb.actions import KB_ENTRY_FACTS_CHANGED
from app.kb.fact_lines import build, lines_of, text_of
from app.kb.models import KbEntry, KbFacts
from app.kb.service import Draft, PlatformAuthor
from app.vault import secret_scan
from app.vault.door import VaultUnavailable, door

logger = logging.getLogger(__name__)

REFRESH = timedelta(hours=6)
BATCH = 200  # the most servers of one pass
EVERY = 300


def _due() -> Select:
    """The IDs of the servers whose facts may be refreshed now: first those without facts or a profile, then the
    oldest."""
    system = and_(ServerCheck.server_id == Server.id, ServerCheck.kind == "system", ServerCheck.data_at.is_not(None))
    own = and_(KbFacts.entry_id == KbEntry.id, KbFacts.server_id == Server.id)
    return (
        select(Server.id)
        .join(ServerStatus, ServerStatus.server_id == Server.id)
        .join(ServerCheck, system)
        .outerjoin(KbEntry, KbEntry.profile_server_id == Server.id)
        .outerjoin(KbFacts, own)
        .where(
            Server.os == "linux",
            ServerStatus.state != "not_monitored",
            or_(KbFacts.refreshed_at.is_(None), KbFacts.refreshed_at < func.now() - REFRESH),
        )
        .order_by(KbFacts.refreshed_at.nulls_first(), Server.id)
    )


async def run_pass(sessions: async_sessionmaker[AsyncSession] = SessionLocal) -> int:
    """Refreshes the facts that are due, of at most BATCH servers, each in a transaction of its own. Returns how many
    it refreshed: none while another backend works."""
    async with loops.one_at_a_time(sessions, loops.FACTS) as taken:
        return await _pass(sessions) if taken else 0


async def _pass(sessions: async_sessionmaker[AsyncSession]) -> int:
    refreshed = 0
    tried: list[UUID] = []  # each once, so that those that fail never keep the others from their turn
    while refreshed < BATCH:
        async with sessions() as db:
            server_id = await db.scalar(_due().where(Server.id.not_in(tried)).limit(1))
        if server_id is None:
            break
        tried.append(server_id)
        try:
            refreshed += await _refresh(sessions, server_id)
            continue
        except VaultUnavailable:
            logger.warning("the vault door does not answer: the servers' facts wait")
            break
        except HTTPException as refused:
            if refused.status_code == 503:  # the vault door again, when it was asked for the new profile
                logger.warning("the vault door does not answer: the servers' facts wait")
                break
            if refused.status_code == 409:  # someone wrote the server's profile just now: the next pass fills it
                continue
            reason = refused.detail if isinstance(refused.detail, str) else refused.detail["reason"]
        except AuditChainBusy:
            raise
        except Exception as error:  # its text may hold the server's
            reason = type(error).__name__
        logger.error("no facts for server=%s (%s)", server_id, reason)
    return refreshed


async def _refresh(sessions: async_sessionmaker[AsyncSession], server_id: UUID) -> bool:
    """Brings the server's facts up to date, unless they are no longer due once its row is locked."""
    async with sessions() as db:
        # Not a full lock: a person who saves the profile holds the entry and then needs the server for its link.
        server = await db.scalar(select(Server).where(Server.id == server_id).with_for_update(key_share=True))
        if await db.scalar(_due().where(Server.id == server_id)) is None:
            return False
        entry = await db.scalar(select(KbEntry).where(KbEntry.profile_server_id == server_id).with_for_update())
        stored = None if entry is None else (await service.facts_of(db, [entry.id])).get(entry.id)
        if stored is not None and stored.server_id != server_id:
            stored = None  # of the server the profile was about before
        lines, data_at = await _read(db, server_id)
        source = sha256(text_of(lines).encode()).hexdigest()
        if stored is not None and stored.data["source"] == source:
            stored.data_at, stored.refreshed_at = data_at, func.now()
            await db.commit()
            return True

        text = await _redacted(server.server_group_id, text_of(lines))
        before = {} if stored is None else dict(stored.data["lines"])
        if entry is None:
            draft = Draft(title=server.name, body="", tags=[], server_ids=[server_id])
            saved = await service.create(db, PlatformAuthor(), server.server_group_id, "server_profile", draft)
            entry = saved.entry
        # An entry that was the server's profile before may still hold its facts.
        await db.execute(delete(KbFacts).where(or_(KbFacts.entry_id == entry.id, KbFacts.server_id == server_id)))
        data = {"lines": [list(line) for line in lines_of(text)], "source": source}
        db.add(
            KbFacts(
                entry_id=entry.id, server_id=server_id, data=data, text=text, data_at=data_at, refreshed_at=func.now()
            )
        )
        body = (await service.current_bodies(db, [entry]))[entry.id]
        entry.search = search.vector_of(entry.title, entry.tags, body, text)
        await db.flush()
        labels = _changed(before, dict(data["lines"]))
        if labels:  # none when only a secret in them changed
            await record(db, _event(entry, labels))
        await db.commit()
    return True


async def _read(db: AsyncSession, server_id: UUID) -> tuple[list[tuple[str, str]], datetime]:
    """The facts' lines from what the collector stored, and when the server last told its system's."""
    checks = {check.kind: check for check in await db.scalars(select(ServerCheck).filter_by(server_id=server_id))}
    containers = await db.execute(select(Container.name, Container.image).where(Container.server_id == server_id))
    lines = build({kind: check.data for kind, check in checks.items()}, [(name, image) for name, image in containers])
    return lines, checks["system"].data_at


async def _redacted(group_id: UUID, text: str) -> str:
    """The facts' text without the group's secrets and with its secret-like text masked, line by line, as what
    looks like a secret on one line must not take the lines after it."""
    [redacted], _ = await door().redact_group(group_id, [text])
    return "\n".join(secret_scan.mask(line)[0] for line in redacted.split("\n"))


def _changed(before: dict[str, str], after: dict[str, str]) -> Sequence[str]:
    """The labels whose value is new or another, then those that have gone."""
    changed = [label for label, value in after.items() if before.get(label) != value]
    return changed + [label for label in before if label not in after]


def _event(entry: KbEntry, labels: Sequence[str]) -> Event:
    return Event(
        action=KB_ENTRY_FACTS_CHANGED,
        actor=Actor.system("backend"),
        target=Target(type="kb_entry", id=str(entry.id), name=entry.title),
        context={"server_group_id": str(entry.server_group_id)},
        change={"labels": list(labels)},
    )


async def leave(db: AsyncSession, server_id: UUID) -> list[Event]:
    """Takes the facts off the profile of a server that moves to another group or is deleted; the caller holds the
    server's row and has not removed its links yet. A profile the platform made and nobody wrote notes in is deleted;
    any other keeps its notes and is no longer found by the facts. Gives the events for the caller to record last."""
    await db.execute(delete(KbFacts).where(KbFacts.server_id == server_id))
    entry = await db.scalar(select(KbEntry).where(KbEntry.profile_server_id == server_id).with_for_update())
    if entry is None:
        return []
    body = (await service.current_bodies(db, [entry]))[entry.id]
    if entry.state == "platform" and not body:
        return [await service.remove(db, PlatformAuthor(), entry)]
    entry.search = search.vector_of(entry.title, entry.tags, body)
    await db.flush()
    return []


class FactsLoop:
    async def run(self) -> None:
        """A pass, then again every EVERY seconds, until it is cancelled. A failed pass is logged, without the error's
        text, and the next one goes on."""
        while True:
            try:
                await run_pass()
            except (SQLAlchemyError, AuditChainBusy, OSError) as error:
                logger.error("the pass over the servers' facts failed (%s)", type(error).__name__)
            await asyncio.sleep(EVERY)
