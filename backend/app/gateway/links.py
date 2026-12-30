"""What ties a resolution to the session that wrote it: the commands that ran, taken from the platform's own records and
never from what an agent says. Of an execution it reads only the columns the gateway's role may: where and when it ran,
never the command or its output."""

from uuid import UUID

from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import ToolCall
from app.approvals.models import Execution
from app.inventory.models import Server
from app.kb.models import KbEntry, KbEntryCommand, KbVersion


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
