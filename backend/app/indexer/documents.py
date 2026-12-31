"""Builds documents from PostgreSQL's current state, a page of one entity at a time. A Draft keeps its texts apart from
what is not redacted: IDs, the reader list and fixed words. finished() redacts and only then cuts the title.

Queries name their columns, never a whole model: the indexer's role may read only those (migration 0042)."""

import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.models import RoleGrant
from app.agents.models import AgentMessage, AgentSession, ToolCall
from app.approvals.models import Approval
from app.approvals.views import proposal_state
from app.audit.models import AuditEvent
from app.auth.models import User
from app.inventory.models import Server, ServerGroup, ServerTag
from app.kb.models import SUMMARY, KbEntry, KbEntryServer, KbVersion
from app.kb.redaction import mask_texts
from app.kb.schemas import MAX_BODY
from app.remote.models import RemoteSession
from app.search import readers
from app.vault.models import Secret

logger = logging.getLogger("app.indexer")
TITLE = 200
AUDIT_DAYS = 90
INDEX_OF = {
    "server": "servers",
    "server_group": "servers",
    "kb_entry": "kb",
    "agent_session": "sessions",
    "remote_session": "sessions",
    "proposal": "approvals",
    "secret": "secrets",
    "user": "users",
    "audit_event": "audit",
}


@dataclass(frozen=True)
class Draft:
    id: str
    type: str
    readers: list[str]
    updated_at: datetime
    texts: dict[str, str | list[str]]  # "title" is always there
    group_ids: list[str] = field(default_factory=list)
    fixed: dict[str, Any] = field(default_factory=dict)


def audit_since(now: datetime) -> datetime:
    """Midnight UTC, 90 days back: the builder, the count and the clean-up share it."""
    midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=AUDIT_DAYS)


async def finished(drafts: Sequence[Draft]) -> list[dict]:
    """The documents, each text redacted. VaultError when the vault door does not answer."""
    flat: list[str] = []
    for draft in drafts:
        for name, value in draft.texts.items():
            for text in [value] if isinstance(value, str) else value:
                # Cut before redaction, it could keep half a secret.
                if len(text) > MAX_BODY:
                    logger.warning("Left out a text too long to redact: %s %s, %s", draft.type, draft.id, name)
                    text = ""
                flat.append(text)
    clean = iter(await mask_texts(None, flat) if flat else [])
    out = []
    for draft in drafts:
        texts = {
            name: next(clean) if isinstance(value, str) else [next(clean) for _ in value]
            for name, value in draft.texts.items()
        }
        texts["title"] = " ".join(texts["title"].split())[:TITLE]
        out.append(
            {
                "id": draft.id,
                "type": draft.type,
                "readers": draft.readers,
                "group_ids": draft.group_ids,
                "updated_at": int(draft.updated_at.timestamp()),
                **draft.fixed,
                **texts,
            }
        )
    return out


async def _servers(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    tags = defaultdict(list)
    for server_id, tag in await db.execute(
        select(ServerTag.server_id, ServerTag.tag).where(ServerTag.server_id.in_(ids)).order_by(ServerTag.tag)
    ):
        tags[server_id].append(tag)
    rows = await db.execute(
        select(
            Server.id, Server.name, Server.address, Server.os, Server.role, Server.updated_at,
            Server.server_group_id, ServerGroup.name.label("group"),
        )
        .join(ServerGroup, ServerGroup.id == Server.server_group_id)
        .where(Server.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "server", readers.of_group(r.server_group_id), r.updated_at,
            {"title": r.name, "address": r.address, "role": r.role or "", "group": r.group, "tags": tags[r.id]},
            [str(r.server_group_id)], {"os": r.os},
        )
        for r in rows
    ]


async def _groups(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    rows = await db.execute(
        select(ServerGroup.id, ServerGroup.name, ServerGroup.description, ServerGroup.created_at)
        .where(ServerGroup.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "server_group", readers.of_group(r.id), r.created_at,
            {"title": r.name, "description": r.description or ""}, [str(r.id)],
        )
        for r in rows
    ]


async def _users(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    roles = defaultdict(set)
    for user_id, role in await db.execute(
        select(RoleGrant.user_id, RoleGrant.role).where(RoleGrant.user_id.in_(ids))
    ):
        roles[user_id].add(role)
    rows = await db.execute(
        select(User.id, User.name, User.email, User.platform_role, User.disabled_at, User.created_at)
        .where(User.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "user", readers.of_user(), r.created_at, {"title": r.name, "email": r.email},
            fixed={
                "role": [r.platform_role] if r.platform_role else sorted(roles[r.id]),
                "disabled": r.disabled_at is not None,
            },
        )
        for r in rows
    ]


async def _secrets(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    rows = await db.execute(
        select(
            Secret.id, Secret.server_group_id, Secret.name, Secret.description, Secret.type, Secret.env_var,
            Secret.updated_at,
        )
        .where(Secret.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "secret", readers.of_secret(r.server_group_id), r.updated_at,
            {"title": r.name, "description": r.description or "", "env_var": r.env_var or ""},
            [str(r.server_group_id)] if r.server_group_id else [], {"kind": r.type},
        )
        for r in rows
    ]


async def _kb_entries(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    linked = defaultdict(list)
    for entry_id, name in await db.execute(
        select(KbEntryServer.entry_id, Server.name)
        .join(Server, Server.id == KbEntryServer.server_id)
        .where(KbEntryServer.entry_id.in_(ids))
        .order_by(Server.name)
    ):
        linked[entry_id].append(name)
    rows = await db.execute(
        select(
            KbEntry.id, KbEntry.server_group_id, KbEntry.type, KbEntry.title, KbEntry.tags, KbEntry.reader_user_id,
            KbEntry.updated_at, KbVersion.body,
        )
        .join(KbVersion, (KbVersion.entry_id == KbEntry.id) & (KbVersion.number == KbEntry.current_version))
        .where(KbEntry.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "kb_entry", readers.of_kb_entry(r.type == SUMMARY, r.server_group_id, r.reader_user_id),
            r.updated_at, {"title": r.title, "body": r.body, "tags": list(r.tags), "servers": linked[r.id]},
            [str(r.server_group_id)] if r.server_group_id else [], {"kind": r.type},
        )
        for r in rows
    ]


async def _agent_sessions(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    first = {}
    for session_id, content in await db.execute(
        select(AgentMessage.session_id, AgentMessage.content)
        .where(AgentMessage.session_id.in_(ids), AgentMessage.role == "user")
        .ext(distinct_on(AgentMessage.session_id))
        .order_by(AgentMessage.session_id, AgentMessage.seq)
    ):
        text = content.get("text") if isinstance(content, dict) else None
        first[session_id] = text if isinstance(text, str) else ""
    servers = defaultdict(set)
    for session_id, name in await db.execute(
        select(ToolCall.session_id, Approval.server_name)
        .join(Approval, Approval.tool_call_id == ToolCall.id)
        .where(ToolCall.session_id.in_(ids))
    ):
        servers[session_id].add(name)
    rows = await db.execute(
        select(
            AgentSession.id, AgentSession.user_id, AgentSession.title, AgentSession.started_at, AgentSession.ended_at,
            User.name,
        )
        .join(User, User.id == AgentSession.user_id)
        .where(AgentSession.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "agent_session", readers.of_agent_session(r.user_id), r.ended_at or r.started_at,
            {
                "title": r.title or first.get(r.id, ""),
                "first_message": first.get(r.id, ""),
                "servers": sorted(servers[r.id]),
                "person": r.name,
            },
        )
        for r in rows
    ]


async def _remote_sessions(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    rows = await db.execute(
        select(
            RemoteSession.id, RemoteSession.server_name, RemoteSession.server_group_id, RemoteSession.account,
            RemoteSession.reason, RemoteSession.started_at, RemoteSession.ended_at, User.name,
        )
        .join(User, User.id == RemoteSession.user_id)
        .where(RemoteSession.id.in_(ids))
    )
    return [
        Draft(
            str(r.id), "remote_session", readers.of_remote_session(), r.ended_at or r.started_at,
            {
                "title": f"{r.account} on {r.server_name}",
                "servers": [r.server_name],
                "account": r.account,
                "reason": r.reason or "",
                "person": r.name,
            },
            [str(r.server_group_id)],
        )
        for r in rows
    ]


def _command_text(kind: str, command: str) -> str:
    """A command as it is; of a file write its path, then its content or the text of its edits."""
    if kind != "file_write":
        return command
    written = json.loads(command)
    parts = [written["path"], written.get("content") or ""]
    for edit in written.get("edits") or []:
        parts += [value for value in edit.values() if isinstance(value, str)]
    return "\n".join(part for part in parts if part)


async def _proposals(db: AsyncSession, ids: list[UUID], now: datetime) -> list[Draft]:
    rows = defaultdict(list)
    for r in await db.execute(
        select(
            Approval.tool_call_id, Approval.step, Approval.server_name, Approval.command, Approval.secret_names,
            Approval.kind, Approval.state, Approval.reason, Approval.created_at, Approval.decided_at,
            Server.server_group_id,
        )
        .outerjoin(Server, Server.id == Approval.server_id)
        .where(Approval.tool_call_id.in_(ids))
        .order_by(Approval.step, func.lower(Approval.server_name), Approval.id)
    ):
        rows[r.tool_call_id].append(r)
    calls = await db.execute(
        select(ToolCall.id, ToolCall.arguments, ToolCall.state, ToolCall.detail, AgentSession.user_id)
        .join(AgentSession, AgentSession.id == ToolCall.session_id)
        .where(ToolCall.id.in_(ids))
    )
    drafts = []
    for call in calls:
        every = rows[call.id]
        if not every:  # not a proposal
            continue
        live = [r for r in every if r.state != "replaced"]
        # A replaced row still counts for who may read, as in app.approvals.views.readable.
        groups = {r.server_group_id for r in every if r.server_group_id is not None}
        asked = call.arguments.get("reason") if isinstance(call.arguments, dict) else None
        commands = list(dict.fromkeys(_command_text(r.kind, r.command) for r in live))
        reasons = [asked] if isinstance(asked, str) else []
        reasons += dict.fromkeys(r.reason for r in live if r.reason)
        drafts.append(
            Draft(
                str(call.id), "proposal", readers.of_proposal(groups, call.user_id),
                max(t for r in every for t in (r.created_at, r.decided_at) if t is not None),
                {
                    "title": commands[0] if commands else "",
                    "commands": commands,
                    "servers": list(dict.fromkeys(r.server_name for r in live)),
                    "secret_names": sorted({name for r in live for name in r.secret_names}),
                    "reason": reasons,
                },
                sorted(str(g) for g in groups), {"state": proposal_state(call, live)},
            )
        )
    return drafts


def _audit_command(detail: dict | None, change: dict | None) -> str:
    """The command an event tells of: what ran, or what an edit changed it to."""
    found = (detail or {}).get("command")
    if not isinstance(found, str):
        changed = (change or {}).get("command")
        found = changed.get("after") if isinstance(changed, dict) else None
    return found if isinstance(found, str) else ""


async def _audit_events(db: AsyncSession, ids: list[int], now: datetime) -> list[Draft]:
    e = AuditEvent
    rows = await db.execute(
        select(
            e.seq, e.time, e.actor_type, e.actor_id, e.actor_name, e.on_behalf_of_id, e.on_behalf_of_name, e.action,
            e.target_type, e.target_id, e.target_name, e.context, e.reason, e.change, e.result, e.result_detail,
        )
        .where(e.seq.in_(ids), *_all("audit_event", now))
    )
    drafts = []
    for r in rows:
        context = r.context or {}
        groups = {context.get("server_group_id"), r.target_id if r.target_type == "server_group" else None} - {None}
        drafts.append(
            Draft(
                str(r.seq), "audit_event",
                readers.of_audit_event(
                    r.actor_type, r.actor_id, r.on_behalf_of_id, context, r.target_type, r.target_id
                ),
                r.time,
                {
                    "title": f"{r.action} {r.target_name or ''}",
                    "actor": r.actor_name,
                    "on_behalf_of": r.on_behalf_of_name or "",
                    "target": r.target_name or "",
                    "reason": r.reason or "",
                    "command": _audit_command(r.result_detail, r.change),
                },
                sorted(groups), {"action": r.action, "result": r.result},
            )
        )
    return drafts


Builder = Callable[[AsyncSession, list, datetime], Awaitable[list[Draft]]]
BUILDERS: dict[str, Builder] = {
    "server": _servers,
    "server_group": _groups,
    "kb_entry": _kb_entries,
    "agent_session": _agent_sessions,
    "remote_session": _remote_sessions,
    "proposal": _proposals,
    "secret": _secrets,
    "user": _users,
    "audit_event": _audit_events,
}
_KEYS = {
    "server": Server.id,
    "server_group": ServerGroup.id,
    "kb_entry": KbEntry.id,
    "agent_session": AgentSession.id,
    "remote_session": RemoteSession.id,
    "proposal": ToolCall.id,
    "secret": Secret.id,
    "user": User.id,
    "audit_event": AuditEvent.seq,
}


def _all(entity: str, now: datetime) -> list[ColumnElement[bool]]:
    """The conditions that select every item of the entity that has a document."""
    if entity == "proposal":
        return [exists(select(Approval.id).where(Approval.tool_call_id == ToolCall.id))]
    if entity == "audit_event":
        return [AuditEvent.time >= audit_since(now)]
    return []


def _key(entity: str, item_id: str) -> int | UUID:
    """An audit event is known by its number, everything else by a UUID."""
    return int(item_id) if entity == "audit_event" else UUID(item_id)


async def build(db: AsyncSession, entity: str, ids: Sequence[str], now: datetime) -> dict[str, Draft]:
    """The drafts by ID. An ID that is not in the result has no document any more."""
    return {draft.id: draft for draft in await BUILDERS[entity](db, [_key(entity, i) for i in ids], now)}


async def page(db: AsyncSession, entity: str, after: str | None, limit: int, now: datetime) -> list[str]:
    """The next IDs of the entity, in the order of its key."""
    key, where = _KEYS[entity], _all(entity, now)
    if after is not None:
        where.append(key > _key(entity, after))
    return [str(i) for i in await db.scalars(select(key).where(*where).order_by(key).limit(limit))]


async def count(db: AsyncSession, index: str, now: datetime) -> int:
    """How many documents the index should hold."""
    total = 0
    for entity, name in INDEX_OF.items():
        if name == index:
            total += await db.scalar(select(func.count(_KEYS[entity])).where(*_all(entity, now)))
    return total
