"""The expiry of undecided approvals. Every INTERVAL seconds the sweeper marks the pending approvals past their
expires_at as expired, in one transaction with one approval.expired event per tool call. A decided row is not touched:
the database refuses to change it anyway. After a sweep that expired rows, the inbox sockets are told to look."""

import asyncio
import logging
from collections import defaultdict
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.approvals import actions, inbox_live
from app.approvals.models import Approval
from app.audit import Actor, AuditChainBusy, Event, Target, record
from app.core.db import SessionLocal
from app.inventory.models import Server

logger = logging.getLogger(__name__)

INTERVAL = 30


async def sweep(sessions: async_sessionmaker[AsyncSession] = SessionLocal) -> int:
    """Expires every pending approval past its time. Returns how many it expired."""
    async with sessions() as db:
        expired = (
            await db.execute(
                update(Approval)
                .where(Approval.state == "pending", Approval.expires_at <= func.now())
                .values(state="expired", decided_at=func.now())
                .returning(Approval.id, Approval.tool_call_id, Approval.server_id)
            )
        ).all()
        if not expired:
            await db.rollback()
            return 0
        servers: dict[UUID, list[UUID | None]] = defaultdict(list)
        for row in expired:
            servers[row.tool_call_id].append(row.server_id)
        server_ids = {row.server_id for row in expired if row.server_id is not None}
        query = select(Server.id, Server.server_group_id).where(Server.id.in_(server_ids))
        groups = dict((await db.execute(query)).all())
        for tool_call_id, rows in servers.items():
            context = {"tool_call_id": str(tool_call_id)}
            # A removed server names no group; the proposal's other servers may still do.
            group_ids = [groups[server_id] for server_id in rows if server_id in groups]
            if group_ids:
                context["server_group_id"] = str(group_ids[0])
            # record() last: it holds the audit chain lock until the commit.
            await record(
                db,
                Event(
                    action=actions.APPROVAL_EXPIRED,
                    actor=Actor.system("approvals"),
                    target=Target(type="proposal", id=str(tool_call_id)),
                    context=context,
                    result_detail={"approvals": len(rows)},
                ),
            )
        await db.commit()
    await inbox_live.changed()
    return len(expired)


class ApprovalSweeper:
    async def run(self) -> None:
        """Sweeps, then again every INTERVAL seconds, until it is cancelled. A failed sweep is logged and retried at the
        next one."""
        while True:
            try:
                await sweep()
            except (SQLAlchemyError, AuditChainBusy, OSError):
                logger.exception("Could not expire the approvals past their time")
            await asyncio.sleep(INTERVAL)
