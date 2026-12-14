"""The answers of the /api/audit routes."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from app.audit.catalog import category_of
from app.audit.models import AuditEvent
from app.audit.tree import Chain, ChainNode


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


class EventItem(BaseModel):
    type: Literal["event"] = "event"
    event: EventOut


class NodeItem(BaseModel):
    type: Literal["node"] = "node"
    node: "NodeOut"


class NodeOut(BaseModel):
    kind: str
    id: str
    title: str
    status: str | None
    risk_class: str | None
    items: list[Annotated[EventItem | NodeItem, Field(discriminator="type")]]


class StorySummary(BaseModel):
    id: str
    requested_at: datetime
    profile: str | None
    model: str | None
    person: dict[str, str | None] | None  # {id, name}
    servers: list[str]
    first: str | None
    steps: int
    risk_class: str | None
    outcome: str
    decided_by: list[str]
    seconds_to_decision: int | None


class Story(StorySummary):
    reason: str | None
    expected_effect: str | None
    undo: str | None
    events: list[EventOut]
    next: EventOut | None


class StoryPage(BaseModel):
    items: list[StorySummary]
    next_before: str | None


class AgentSessionRow(BaseModel):
    id: str
    person: dict[str, str]  # {id, name}
    profile: str
    model: str | None
    title: str | None
    started_at: datetime
    ended_at: datetime | None
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None  # None when no message has a cost


class AgentSessionPage(BaseModel):
    items: list[AgentSessionRow]
    next_before: str | None


class NamedOption(BaseModel):
    id: str
    name: str


class ServerOption(NamedOption):
    group_id: str


class CategoryOption(BaseModel):
    key: str
    label: str


class AuditOptions(BaseModel):
    """What the filter pickers offer: only what the reader may see."""

    people: list[NamedOption]
    profiles: list[str]
    models: list[str]
    systems: list[str]
    categories: list[CategoryOption]
    actions: list[str]
    servers: list[ServerOption]
    groups: list[NamedOption]
    tags: list[str]


class ChainOut(BaseModel):
    root: NodeOut | None
    count: int
    first_time: datetime | None
    last_time: datetime | None
    truncated: bool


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


def node_out(node: ChainNode) -> NodeOut:
    items: list[EventItem | NodeItem] = [
        NodeItem(node=node_out(item)) if isinstance(item, ChainNode) else EventItem(event=event_out(item))
        for item in node.items
    ]
    return NodeOut(
        kind=node.kind, id=node.id, title=node.title, status=node.status, risk_class=node.risk_class, items=items
    )


def chain_out(chain: Chain) -> ChainOut:
    return ChainOut(
        root=node_out(chain.root) if chain.root is not None else None,
        count=chain.count,
        first_time=chain.first_time,
        last_time=chain.last_time,
        truncated=chain.truncated,
    )


def summary_out(folded: dict[str, Any]) -> StorySummary:
    return StorySummary.model_validate({key: folded[key] for key in StorySummary.model_fields})


def story_out(folded: dict[str, Any]) -> Story:
    events = [event_out(e) for e in folded["events"]]
    after = event_out(folded["next"]) if folded["next"] is not None else None
    return Story.model_validate({**folded, "events": events, "next": after})
