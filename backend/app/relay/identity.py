"""From a checked relay token to what the relay serves: the session's profile, its API base and when its key last
changed. It also reads the profile's token budget and the session's usage count. It is read again at every request, so
an ended session, a disabled person or a changed profile applies to the next one. An ended session is still served
while its write-up runs. Only the columns the relay's role may select are read, never a whole row."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import AgentProfile, AgentSession, AgentWriteUp
from app.auth.models import User
from app.relay import usage_count

INVALID_TOKEN = "invalid_token"
SESSION_ENDED = "session_ended"
PERSON_DISABLED = "person_disabled"
NO_PROFILE = "no_profile"
NO_UPSTREAM = "no_upstream"
NO_KEY = "no_key"
TOKEN_BUDGET = "token_budget"
UNCOUNTED_API = "uncounted_api"


@dataclass(frozen=True)
class Served:
    session_id: UUID
    profile_id: UUID
    api_base: str
    key_changed_at: datetime
    token_budget: int | None
    tokens_used: int


class Refused(Exception):
    """The token names no session the relay may serve; `status` is the HTTP status of the answer."""

    def __init__(self, reason: str, status: int):
        super().__init__(reason)
        self.reason = reason
        self.status = status


async def served(db: AsyncSession, session_id: UUID) -> Served:
    """What the session's requests go to, or Refused."""
    query = select(AgentSession.user_id, AgentSession.agent_profile_id, AgentSession.ended_at).where(
        AgentSession.id == session_id
    )
    session = (await db.execute(query)).one_or_none()
    if session is None:
        raise Refused(INVALID_TOKEN, 401)
    if session.ended_at is not None:
        running = select(AgentWriteUp.session_id).where(
            AgentWriteUp.session_id == session_id, AgentWriteUp.state == "running"
        )
        if await db.scalar(running) is None:
            raise Refused(SESSION_ENDED, 403)
    disabled_at = await db.scalar(select(User.disabled_at).where(User.id == session.user_id))
    if disabled_at is not None:
        raise Refused(PERSON_DISABLED, 403)
    profile = None
    if session.agent_profile_id is not None:
        query = select(AgentProfile.api_base, AgentProfile.key_changed_at, AgentProfile.token_budget).where(
            AgentProfile.id == session.agent_profile_id
        )
        profile = (await db.execute(query)).one_or_none()
    if profile is None:
        raise Refused(NO_PROFILE, 409)
    if not profile.api_base:
        raise Refused(NO_UPSTREAM, 409)
    if profile.key_changed_at is None:
        raise Refused(NO_KEY, 409)
    return Served(
        session_id,
        session.agent_profile_id,
        profile.api_base,
        profile.key_changed_at,
        profile.token_budget,
        await usage_count.tokens_used(db, session_id),
    )
