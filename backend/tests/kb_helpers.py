"""Authors and saves for the knowledge base's tests: a person, an agent session or the platform writes through the
service in an app session of its own, committed like a request's. And servers the collector has read, for the facts of
their profiles."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from agents_helpers import make_session
from auth_helpers import make_server
from conftest import owner_session
from sqlalchemy import select

from app.access.deps import access_of
from app.access.permissions import Access
from app.agents.models import AgentSession
from app.auth.models import User
from app.checks.models import ServerCheck
from app.core.db import SessionLocal
from app.inventory.models import Server, ServerStatus
from app.kb import service
from app.kb.models import KbEntry, KbEntryServer
from app.kb.service import AgentAuthor, Draft, PersonAuthor, PlatformAuthor

GIB = 1024**3
SEEN = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
SYSTEM = {
    "os": "Debian GNU/Linux 12 (bookworm)",
    "kernel": "6.8.0-149-generic",
    "cpus": 4,
    "memory_bytes": 16 * GIB,
    "disks": [{"mount": "/", "size_bytes": 100 * GIB}],
    "ports": [22, 443],
}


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


async def monitored(group_id: UUID, name: str, *, os: str = "linux", state: str = "reachable") -> Server:
    """A server the collector has a status and a good `system` check of."""
    server = await make_server(group_id, name, os=os)
    reason = {"reachable": None, "unreachable": "unreachable", "not_monitored": "host_key_not_pinned"}[state]
    async with owner_session() as db:
        db.add(ServerStatus(server_id=server.id, state=state, reason=reason))
        await db.commit()
    await checked(server.id)
    return server


async def checked(server_id: UUID, at: datetime = SEEN, **over: Any) -> None:
    """The server's `system` check answered at `at`. `over` replaces fields of what it told."""
    async with owner_session() as db:
        await db.merge(
            ServerCheck(
                server_id=server_id, kind="system", status="ok", checked_at=at, data=SYSTEM | over, data_at=at
            )
        )
        await db.commit()
