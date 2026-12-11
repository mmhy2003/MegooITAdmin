"""From a checked session token to who calls: the agent session, its person, what the person may see and the groups
closed to the session's profile. It is read again at every call, so an ended session, a disabled person, a changed role
or a changed group rule applies to the next one."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.deps import access_of
from app.access.permissions import Access
from app.agents.models import AgentSession, ServerGroupAgentProfile
from app.audit import Actor, Person
from app.auth.models import User
from app.inventory.models import ServerGroup

INVALID_TOKEN = "invalid_token"
SESSION_ENDED = "session_ended"
PERSON_DISABLED = "person_disabled"
NOT_VISIBLE = "not_visible"
PROFILE_NOT_ALLOWED = "profile_not_allowed"


@dataclass(frozen=True)
class Identity:
    session_id: UUID
    profile: str
    model: str
    person: Person
    access: Access
    profile_id: UUID | None
    # The groups on the rule "listed" that do not list the session's profile: all of them when it has none.
    closed_groups: frozenset[UUID]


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
    allowed = select(ServerGroupAgentProfile.server_group_id).where(
        ServerGroupAgentProfile.agent_profile_id == agent_session.agent_profile_id
    )
    closed = select(ServerGroup.id).where(ServerGroup.agent_profile_rule == "listed", ServerGroup.id.not_in(allowed))
    return Identity(
        session_id=agent_session.id,
        profile=agent_session.profile_name,
        model=agent_session.model or "",
        person=Person(id=str(person.id), name=person.name),
        access=await access_of(db, person.id, person.platform_role),
        profile_id=agent_session.agent_profile_id,
        closed_groups=frozenset((await db.scalars(closed)).all()),
    )


def blocked_in(identity: Identity, group_id: UUID) -> str | None:
    """Why this session may not work in the group: the person does not see it, or the group's rule does not list the
    session's profile. None when it may."""
    if not identity.access.sees(group_id):
        return NOT_VISIBLE
    if group_id in identity.closed_groups:
        return PROFILE_NOT_ALLOWED
    return None


def open_groups(identity: Identity) -> frozenset[UUID] | None:
    """The groups the session may work in, or None when the person sees every group: then only the closed groups are
    left out."""
    visible = identity.access.visible_group_ids()
    return None if visible is None else frozenset(visible) - identity.closed_groups


def actor(identity: Identity) -> Actor:
    return Actor.agent(identity.session_id, identity.profile, identity.model)
