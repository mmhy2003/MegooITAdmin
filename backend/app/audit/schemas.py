"""The answers of the /api/audit routes."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.audit.catalog import category_of
from app.audit.models import AuditEvent


class ActorOut(BaseModel):
    type: str
    id: str | None
    name: str
    details: dict[str, Any]


class EventOut(BaseModel):
    seq: int
    time: datetime
    actor: ActorOut
    on_behalf_of: dict[str, str | None] | None  # {id, name}
    action: str
    category: str
    target: dict[str, str | None] | None  # {type, id, name}
    context: dict[str, str]
    source: dict[str, Any]  # {ip, user_agent, auth_method, mfa}
    reason: str | None
    change: dict[str, Any] | None
    result: str
    result_detail: dict[str, Any] | None
    risk_class: str | None
    hash: str  # hex
    prev_hash: str


class EventPage(BaseModel):
    items: list[EventOut]
    next_before: str | None


class OutputOut(BaseModel):
    output: str | None
    truncated: bool
    exit_status: int | None


def event_out(e: AuditEvent) -> EventOut:
    """One event as the Audit page reads it: its columns grouped, its category, and its hashes in hex."""
    has_person = e.on_behalf_of_id is not None or e.on_behalf_of_name is not None
    return EventOut(
        seq=e.seq,
        time=e.time,
        actor=ActorOut(type=e.actor_type, id=e.actor_id, name=e.actor_name, details=e.actor_details),
        on_behalf_of={"id": e.on_behalf_of_id, "name": e.on_behalf_of_name} if has_person else None,
        action=e.action,
        category=category_of(e.action).key,
        target={"type": e.target_type, "id": e.target_id, "name": e.target_name} if e.target_type else None,
        context=e.context,
        source={
            "ip": str(e.source_ip) if e.source_ip is not None else None,
            "user_agent": e.user_agent,
            "auth_method": e.auth_method,
            "mfa": e.mfa,
        },
        reason=e.reason,
        change=e.change,
        result=e.result,
        result_detail=e.result_detail,
        risk_class=e.risk_class,
        hash=e.hash.hex(),
        prev_hash=e.prev_hash.hex(),
    )
