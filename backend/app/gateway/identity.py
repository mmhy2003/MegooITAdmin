"""From a checked session token to who calls: the agent session, its person and what the person may see. It is read
again at every call, so an ended session, a disabled person or a changed role applies to the next one."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import access_of
from app.access.permissions import Access
from app.agents.models import AgentSession
from app.audit import Actor, Person
from app.auth.models import User

INVALID_TOKEN = "invalid_token"
SESSION_ENDED = "session_ended"
PERSON_DISABLED = "person_disabled"


@dataclass(frozen=True)
class Identity:
    session_id: UUID
    profile: str
    model: str
    person: Person
    access: Access


class Refused(Exception):
    """The token names no open agent session of a person who may act."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def identify(db: AsyncSession, session_id: UUID) -> Identity:
    """The caller of an agent session, or Refused. The users row is read by its four columns the gateway's role may
    select, never as a whole."""
    agent_session = await db.get(AgentSession, session_id)
    if agent_session is None:
        raise Refused(INVALID_TOKEN)
    if agent_session.ended_at is not None:
        raise Refused(SESSION_ENDED)
    query = select(User.id, User.name, User.platform_role, User.disabled_at).where(User.id == agent_session.user_id)
    person = (await db.execute(query)).one()
    if person.disabled_at is not None:
        raise Refused(PERSON_DISABLED)
    return Identity(
        session_id=agent_session.id,
        profile=agent_session.profile_name,
        model=agent_session.model or "",
        person=Person(id=str(person.id), name=person.name),
        access=await access_of(db, person.id, person.platform_role),
    )


def actor(identity: Identity) -> Actor:
    return Actor.agent(identity.session_id, identity.profile, identity.model)
