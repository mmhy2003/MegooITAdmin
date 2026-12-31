"""The proof behind a resolution, for the people who read the entry: the commands that ran for it, and the sessions in
which it worked. The gateway stored both from the platform's own records (app.gateway.links). An entry may have more
readers than a chat, a proposal or the audit log has, so what a reader may not see there is left out here, and a
command's text is redacted for everyone: a person or an agent may have typed a secret into it."""

import json
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Access
from app.agents.models import AgentSession
from app.approvals.models import Execution
from app.audit import AuditEvent
from app.audit.reading import scope
from app.executor.audit import EXECUTION_FINISHED
from app.inventory.models import Server, ServerGroup
from app.kb import redaction
from app.kb.models import KbEntry, KbEntryCommand, KbWorked
from app.kb.schemas import CommandOut, WorkedOut
from app.vault.crypto import VaultError

PROMOTE_AFTER = 2  # the sessions in which a resolution must have worked before it can become a runbook


async def counts(db: AsyncSession, entry_ids: Sequence[UUID]) -> dict[UUID, int]:
    """In how many sessions each entry worked, by entry ID. An entry that never did is not in it."""
    if not entry_ids:
        return {}
    query = select(KbWorked.entry_id, func.count()).where(KbWorked.entry_id.in_(entry_ids)).group_by(KbWorked.entry_id)
    return {entry_id: count for entry_id, count in await db.execute(query)}


async def worked(db: AsyncSession, access: Access, entry_id: UUID) -> list[WorkedOut]:
    """The sessions in which the entry worked, newest first. A session's ID is only for its person and the platform
    roles, as its chat is. The server and its group are only for those who see the group it is in now, by the names of
    now: the group it was in then may be one the reader does not see. The names of a server deleted since are kept for
    the platform roles alone."""
    query = (
        select(KbWorked, AgentSession.user_id, AgentSession.profile_name, Server, ServerGroup.name)
        .join(AgentSession, AgentSession.id == KbWorked.session_id)
        .outerjoin(Server, Server.id == KbWorked.server_id)
        .outerjoin(ServerGroup, ServerGroup.id == Server.server_group_id)
        .where(KbWorked.entry_id == entry_id)
        .order_by(KbWorked.worked_at.desc(), KbWorked.session_id)
    )
    found = []
    for record, person_id, profile_name, server, group_name in await db.execute(query):
        platform = access.platform_role is not None
        names: tuple[str | None, str | None] = (None, None)
        if server is None:
            if platform:
                names = (record.server_name, record.group_name)
        elif access.sees(server.server_group_id):
            names = (server.name, group_name)
        found.append(
            WorkedOut(
                at=record.worked_at,
                version=record.version,
                evidence=record.evidence,
                server=names[0],
                group=names[1],
                profile_name=profile_name,
                agent_session_id=record.session_id if platform or person_id == access.user_id else None,
            )
        )
    return found


async def commands(db: AsyncSession, access: Access, entry_id: UUID) -> list[CommandOut]:
    """The commands linked to the entry, in the order they ran, each with the number of the audit event of its end when
    the reader may see that event. Their texts are redacted as the entry's own is; while the vault door does not
    answer they are None, so that the entry still opens."""
    query = (
        select(
            Execution.id,
            Execution.server_name,
            Execution.kind,
            Execution.command,
            Execution.exit_status,
            Execution.error,
            Execution.timed_out,
            Execution.finished_at,
            KbEntryCommand.linked_version,
        )
        .join(KbEntryCommand, KbEntryCommand.execution_id == Execution.id)
        .where(KbEntryCommand.entry_id == entry_id)
        .order_by(Execution.started_at, Execution.id)
    )
    ran = (await db.execute(query)).all()
    if not ran:
        return []
    events = await _events(db, access, [row.id for row in ran])
    group_id = await db.scalar(select(KbEntry.server_group_id).where(KbEntry.id == entry_id))
    texts: Sequence[str | None]
    try:
        texts = await redaction.mask_texts(group_id, [text_of(row.kind, row.command) for row in ran])
    except VaultError:
        texts = [None] * len(ran)
    return [
        CommandOut(
            execution_id=row.id,
            server=row.server_name,
            command=text,
            exit_status=row.exit_status,
            error=row.error,
            timed_out=row.timed_out,
            finished_at=row.finished_at,
            linked_version=row.linked_version,
            audit_event=events.get(str(row.id)),
        )
        for row, text in zip(ran, texts, strict=True)
    ]


def text_of(kind: str, command: str) -> str:
    """A command as it ran. Of a file write only its path: its text holds the file's."""
    return json.loads(command)["path"] if kind == "file_write" else command


async def _events(db: AsyncSession, access: Access, execution_ids: Sequence[UUID]) -> dict[str, int]:
    """The numbers of the events of the executions' ends that the reader may see, by execution ID as the events hold
    it."""
    query = select(AuditEvent.context["execution_id"].astext, AuditEvent.seq).where(
        scope(access),
        AuditEvent.action == EXECUTION_FINISHED,
        or_(*[AuditEvent.context.contains({"execution_id": str(id)}) for id in execution_ids]),
    )
    return {execution_id: seq for execution_id, seq in await db.execute(query)}
