"""At the gateway's start, before it takes a call: the tool calls a stopped gateway left pending are ended. Nobody
waits for their answer any more, so each becomes failed with interrupted, with a tool_call.failed event by its agent on
behalf of its person. A proposal approved while the gateway was down never runs. Once it ended some, the approvals inbox
is told to look."""

import logging

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import func

from app.agents.models import AgentSession, ToolCall
from app.approvals import inbox_live
from app.audit import Actor, Event, Person, Result, RiskClass, record
from app.auth.models import User
from app.gateway import audit

logger = logging.getLogger("app.gateway")

INTERRUPTED = "interrupted"


async def end_interrupted(sessions: async_sessionmaker[AsyncSession]) -> int:
    """Ends every pending tool call, one transaction each, and returns how many it ended. A row another listener of
    the gateway ended first is skipped."""
    async with sessions() as db:
        pending = list((await db.scalars(select(ToolCall.id).where(ToolCall.state == "pending"))).all())
    ended = 0
    for tool_call_id in pending:
        async with sessions() as db:
            row = (
                await db.execute(
                    update(ToolCall)
                    .where(ToolCall.id == tool_call_id, ToolCall.state == "pending")
                    .values(state="failed", detail=INTERRUPTED, finished_at=func.now())
                    .returning(ToolCall.session_id, ToolCall.tool, ToolCall.risk_class)
                    .execution_options(synchronize_session=False)
                )
            ).one_or_none()
            if row is None:
                continue
            agent_session = await db.get(AgentSession, row.session_id)
            person = (await db.execute(select(User.id, User.name).where(User.id == agent_session.user_id))).one()
            event = Event(
                action=audit.TOOL_CALL_FAILED,
                actor=Actor.agent(agent_session.id, agent_session.profile_name, agent_session.model or ""),
                on_behalf_of=Person(id=str(person.id), name=person.name),
                result=Result.FAILURE,
                context={"agent_session_id": str(agent_session.id), "tool_call_id": str(tool_call_id)},
                result_detail={"tool": row.tool, "reason": INTERRUPTED},
                risk_class=RiskClass(row.risk_class),
            )
            # record() last: it holds the audit chain lock until the commit.
            await record(db, event)
            await db.commit()
        ended += 1
    if ended:
        logger.info("ended %d tool calls a stop left pending", ended)
        await inbox_live.changed()
    return ended
