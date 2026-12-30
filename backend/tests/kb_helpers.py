"""Authors and saves for the knowledge base's tests: a person, an agent session or the platform writes through the
service in an app session of its own, committed like a request's."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from agents_helpers import make_session
from sqlalchemy import select

from app.access.deps import access_of
from app.access.permissions import Access
from app.agents.models import AgentSession
from app.auth.models import User
from app.core.db import SessionLocal
from app.kb import service
from app.kb.models import KbEntry, KbEntryServer
from app.kb.service import AgentAuthor, Draft, PersonAuthor, PlatformAuthor


async def person_author(user: User, access: Access | None = None) -> PersonAuthor:
    """The person as an author, with their access as the database holds it unless one is given; no source."""
    if access is None:
        async with SessionLocal() as db:
            access = await access_of(db, user.id, user.platform_role)
    return PersonAuthor(user=user, access=access, source=None)


async def agent_author(user: User) -> AgentAuthor:
    """A new agent session of the person, as an author."""
    session_id = await make_session(user.id, None)
    async with SessionLocal() as db:
        session = await db.get(AgentSession, session_id)
    return AgentAuthor(session=session, person_name=user.name)


async def platform_author(user: User, touched: Iterable[UUID] = ()) -> PlatformAuthor:
    """The platform as the author of what it writes about a new agent session of the person, which touched the
    groups."""
    agent = await agent_author(user)
    return PlatformAuthor(session=agent.session, touched_group_ids=tuple(touched))


async def make_summary(user: User, touched: Iterable[UUID] = (), title: str = "Summary", **over: Any) -> KbEntry:
    """The interaction summary of a new agent session of the person. `over` replaces fields of the draft."""
    author = await platform_author(user, touched)
    return (await save_as(author, service.create, None, "interaction_summary", draft(title=title, **over))).entry


def draft(**over: Any) -> Draft:
    values = {"title": "Nginx will not start", "body": "Port 80 was taken.", "tags": ["nginx"], "server_ids": []}
    return Draft(**(values | over))


async def save_as(author, write, *args: Any) -> Any:
    """Calls the service's `write` (create, change, ...) as the author in a session of its own, and commits."""
    async with SessionLocal() as db:
        saved = await write(db, author, *args)
        await db.commit()
        return saved


async def entry_server_ids(entry_id: UUID) -> set[UUID]:
    """The servers the entry links now."""
    async with SessionLocal() as db:
        return set(await db.scalars(select(KbEntryServer.server_id).where(KbEntryServer.entry_id == entry_id)))
