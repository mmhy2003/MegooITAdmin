"""What ties a resolution to the sessions that wrote or followed it: the commands that ran, and whether it worked. All
of it is checked against the platform's own records, never taken from what an agent says. Of an execution it reads only
the columns the gateway's role may: where, when and how it ended, never the command or its output."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Row, and_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import ToolCall
from app.approvals.models import Execution
from app.audit import RiskClass
from app.inventory.models import Server, ServerGroup
from app.kb.models import KbEntry, KbEntryCommand, KbVersion, KbWorked


async def link(db: AsyncSession, session_id: UUID, entry_id: UUID, group_id: UUID | None, version: int) -> int:
    """Links the entry, at its version `version`, to every command of the session that ended on a server that is in the
    group now, also one that failed. A command linked before keeps its version. Returns how many commands of the session
    the entry links; without a group it links none."""
    if group_id is None:
        return 0
    ended = (
        select(literal(entry_id), Execution.id, literal(version))
        .join(ToolCall, ToolCall.id == Execution.tool_call_id)
        .join(Server, Server.id == Execution.server_id)
        .where(
            ToolCall.session_id == session_id, Server.server_group_id == group_id, Execution.finished_at.is_not(None)
        )
    )
    columns = [KbEntryCommand.entry_id, KbEntryCommand.execution_id, KbEntryCommand.linked_version]
    await db.execute(insert(KbEntryCommand).from_select(columns, ended).on_conflict_do_nothing())
    of_session = (
        select(func.count())
        .select_from(KbEntryCommand)
        .join(Execution, Execution.id == KbEntryCommand.execution_id)
        .join(ToolCall, ToolCall.id == Execution.tool_call_id)
        .where(KbEntryCommand.entry_id == entry_id, ToolCall.session_id == session_id)
    )
    return await db.scalar(of_session)


async def resolution_of(db: AsyncSession, session_id: UUID, group_id: UUID) -> UUID | None:
    """The first resolution of the group that the session made, whoever changed it since."""
    return await db.scalar(
        select(KbEntry.id)
        .join(KbVersion, KbVersion.entry_id == KbEntry.id)
        .where(
            KbEntry.type == "resolution",
            KbEntry.server_group_id == group_id,
            KbVersion.number == 1,
            KbVersion.agent_session_id == session_id,
        )
        .order_by(KbEntry.created_at, KbEntry.id)
        .limit(1)
    )


async def wrote(db: AsyncSession, session_id: UUID, entry_id: UUID) -> bool:
    """Whether the session wrote a version of the entry."""
    version = select(KbVersion.number).where(KbVersion.entry_id == entry_id, KbVersion.agent_session_id == session_id)
    return await db.scalar(version.limit(1)) is not None


async def received_at(db: AsyncSession, session_id: UUID, entry_id: UUID) -> datetime | None:
    """When the session first got the entry's text: the platform gave it, or the agent read it. A search that found it
    is not enough."""
    given = ToolCall.arguments["given_entries"].contains([{"entry_id": str(entry_id)}])
    was_read = ToolCall.arguments["entry_id"].astext == str(entry_id)
    return await db.scalar(
        select(func.min(ToolCall.finished_at)).where(
            ToolCall.session_id == session_id,
            ToolCall.state == "run",
            or_(and_(ToolCall.tool == "recall", given), and_(ToolCall.tool == "kb_read", was_read)),
        )
    )


async def changed_after(
    db: AsyncSession, session_id: UUID, group_id: UUID | None, after: datetime | None
) -> Row | None:
    """The server (id, name, group_id, group_name) of the session's newest successful change: after `after` when it is
    given, and on a server that is in the group now when there is one."""
    query = (
        select(Server.id, Server.name, ServerGroup.id.label("group_id"), ServerGroup.name.label("group_name"))
        .select_from(Execution)
        .join(ToolCall, ToolCall.id == Execution.tool_call_id)
        .join(Server, Server.id == Execution.server_id)
        .join(ServerGroup, ServerGroup.id == Server.server_group_id)
        .where(
            ToolCall.session_id == session_id,
            ToolCall.state == "run",
            ToolCall.risk_class.in_([RiskClass.CHANGE.value, RiskClass.DESTRUCTIVE.value]),
            Execution.finished_at.is_not(None),
            Execution.exit_status == 0,
            Execution.error.is_(None),
        )
        .order_by(Execution.finished_at.desc(), Execution.id)
        .limit(1)
    )
    if after is not None:
        query = query.where(Execution.finished_at > after)
    if group_id is not None:
        query = query.where(Server.server_group_id == group_id)
    return (await db.execute(query)).one_or_none()


async def add_worked(
    db: AsyncSession, session_id: UUID, entry_id: UUID, version: int, evidence: str, server: Row
) -> tuple[bool, int]:
    """Records that the entry worked in the session, on the server of changed_after(). A session's first record stays
    as it is. Returns whether this one is new, and in how many sessions the entry worked."""
    record = insert(KbWorked).values(
        entry_id=entry_id,
        session_id=session_id,
        version=version,
        evidence=evidence,
        server_id=server.id,
        server_name=server.name,
        group_name=server.group_name,
    )
    added = await db.scalar(record.on_conflict_do_nothing().returning(KbWorked.entry_id))
    count = await db.scalar(select(func.count()).select_from(KbWorked).where(KbWorked.entry_id == entry_id))
    return added is not None, count
