"""The usage count: the relay's running total of one agent session's input and output tokens, in
agent_session_usage. The relay reads it before each request for the token budget and adds each answer's tokens."""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import AgentSessionUsage


async def tokens_used(db: AsyncSession, session_id: UUID) -> int:
    """Input and output tokens together, 0 without a row."""
    query = select(AgentSessionUsage.input_tokens + AgentSessionUsage.output_tokens).where(
        AgentSessionUsage.session_id == session_id
    )
    return (await db.scalar(query)) or 0


async def add(db: AsyncSession, session_id: UUID, input_tokens: int, output_tokens: int) -> None:
    """Adds one answer's tokens in one statement, then commits."""
    await db.execute(
        text(
            "INSERT INTO agent_session_usage (session_id, input_tokens, output_tokens, updated_at)"
            " VALUES (:id, :i, :o, now()) ON CONFLICT (session_id) DO UPDATE SET"
            " input_tokens = agent_session_usage.input_tokens + EXCLUDED.input_tokens,"
            " output_tokens = agent_session_usage.output_tokens + EXCLUDED.output_tokens, updated_at = now()"
        ),
        {"id": session_id, "i": input_tokens, "o": output_tokens},
    )
    await db.commit()
