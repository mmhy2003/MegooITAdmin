"""An execution's basis: the refusal the database gave for it, and the person it is done for.

The executions trigger refuses a row with its constraint and a DETAIL naming the check that failed; refusal_of turns
that into the reason the door answers. who_asked reads the tool call's agent session and its person, by columns only:
the executor's role may read no more of those tables."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import AgentSession, ToolCall
from app.audit import Person
from app.auth.models import User

NOT_APPROVED = "not_approved"
APPROVAL_USED = "approval_used"

# The DETAIL of executions_approval_check (migrations 0028 and 0035), matched by a piece of its text, to the reason why.
_DETAILS = (
    ("The approval does not exist.", "approval_missing"),
    ("The allowlist entry does not exist.", "allowlist_missing"),
    ("is not approved.", "approval_pending"),
    ("has expired.", "approval_expired"),
    ("The approval is for another server.", "approval_mismatch"),
    ("differ from the approval.", "approval_mismatch"),
    ("kind differs", "approval_mismatch"),
    ("tool call differs", "approval_mismatch"),
    ("is removed.", "allowlist_removed"),
    ("The tool call has ended.", "tool_call_ended"),
)


def refusal_of(error: IntegrityError) -> tuple[str, str | None]:
    """The reason and, for not_approved, why, of a refused executions row. Another error is raised again."""
    cause = error.orig.__cause__ if error.orig is not None else None
    constraint = getattr(cause, "constraint_name", None)
    if constraint == "executions_approval_check":
        detail = getattr(cause, "detail", None) or ""
        for piece, why in _DETAILS:
            if piece in detail:
                return NOT_APPROVED, why
        return NOT_APPROVED, "allowlist_mismatch" if "allowlist entry" in detail else "approval_mismatch"
    if constraint == "executions_approval_id_key":
        return APPROVAL_USED, None
    if constraint == "executions_tool_call_id_fkey":
        return NOT_APPROVED, "tool_call_missing"
    raise error


async def who_asked(session: AsyncSession, tool_call_id: UUID) -> tuple[Person | None, UUID | None]:
    """The person whose agent session made the tool call, and that session. None for what is not found."""
    session_id = await session.scalar(select(ToolCall.session_id).where(ToolCall.id == tool_call_id))
    if session_id is None:
        return None, None
    user_id = await session.scalar(select(AgentSession.user_id).where(AgentSession.id == session_id))
    if user_id is None:
        return None, session_id
    name = await session.scalar(select(User.name).where(User.id == user_id))
    if name is None:
        return None, session_id
    return Person(id=str(user_id), name=name), session_id
