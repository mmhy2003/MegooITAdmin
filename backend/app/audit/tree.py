"""Events folded into the chain's tree, "everything that came from this", and into a proposal's story. Pure: the
caller reads the events, within the reader's scope, and this module only arranges what it is given.

A node is an alert, an agent session, a proposal, an execution or a remote session. Each event is a line of its
deepest node. An execution hangs under its proposal, a proposal under its session, and a session under the first
alert a person sent to it. The chain of an event is the tree of its top ancestor."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.audit.models import AuditEvent

NodeKind = Literal["alert", "agent_session", "proposal", "execution", "remote_session"]
Outcome = Literal["ran", "failed", "rejected", "expired", "waiting"]
CHAIN_CAP = 2000

# From the least to the most strict.
_RISKS = ("platform_read", "server_read", "change", "destructive", "forbidden")
_ALERT_STATES = {"alert.fired": "fired", "alert.resolved": "resolved", "alert.ended": "ended"}
_DECISIONS = ("approval.granted", "approval.rejected")

type _Key = tuple[NodeKind, str]


@dataclass
class ChainNode:
    kind: NodeKind
    id: str
    title: str
    status: str | None
    risk_class: str | None
    items: list["ChainNode | AuditEvent"] = field(default_factory=list)


@dataclass(frozen=True)
class Chain:
    root: ChainNode | None
    count: int
    first_time: datetime | None
    last_time: datetime | None
    truncated: bool


def ids_of(e: AuditEvent) -> dict[str, str]:
    """The chain IDs an event carries: the alert and the agent session from its target or its context, the tool
    call, the execution and the remote session from its context."""
    context = e.context or {}
    found: dict[str, str] = {}
    alert = e.target_id if e.target_type == "alert" else context.get("alert_id")
    session = context.get("agent_session_id") or (e.target_id if e.target_type == "agent_session" else None)
    for name, value in (
        ("alert_id", alert),
        ("agent_session_id", session),
        ("tool_call_id", context.get("tool_call_id")),
        ("execution_id", context.get("execution_id")),
        ("remote_session", context.get("remote_session")),
    ):
        if value:
            found[name] = value
    return found


def outcome_of(events: list[AuditEvent]) -> Outcome:
    """How a proposal ended, from its events."""
    actions = {e.action: e for e in events}
    if "approval.expired" in actions:
        return "expired"
    if "tool_call.run" in actions:
        return "failed" if (actions["tool_call.run"].result_detail or {}).get("failed_at") else "ran"
    if "tool_call.failed" in actions:
        return "failed"
    if "tool_call.rejected" in actions:
        return "rejected"
    return "waiting"


def _ordered(events: list[AuditEvent]) -> list[AuditEvent]:
    return sorted(events, key=lambda e: (e.time, e.seq))


def _strictest(events: list[AuditEvent]) -> str | None:
    risks = [e.risk_class for e in events if e.risk_class in _RISKS]
    return max(risks, key=_RISKS.index) if risks else None


def _first_step(requested: AuditEvent) -> dict[str, Any]:
    steps = (requested.result_detail or {}).get("steps") or [{}]
    return steps[0]


class _Folding:
    """The nodes of a list of events, their parents and the lines of each."""

    def __init__(self, events: list[AuditEvent]) -> None:
        self.ids = {e.seq: ids_of(e) for e in events}
        self.calls: dict[str, list[AuditEvent]] = defaultdict(list)
        for e in events:
            if "tool_call_id" in self.ids[e.seq]:
                self.calls[self.ids[e.seq]["tool_call_id"]].append(e)
        # A tool call is a proposal when it asked for an approval or ran something on a server.
        self.proposals = {
            call
            for call, called in self.calls.items()
            if any(e.action == "approval.requested" or "execution_id" in self.ids[e.seq] for e in called)
        }
        self.lines: dict[_Key, list[AuditEvent]] = defaultdict(list)
        self.parents: dict[_Key, _Key] = {}
        for e in events:
            key = self.node_of(e)
            if key is None:
                continue
            self.lines[key].append(e)
            self._link(e, key)
        self.children: dict[_Key, list[_Key]] = defaultdict(list)
        for child, parent in self.parents.items():
            self.children[parent].append(child)

    def node_of(self, e: AuditEvent) -> _Key | None:
        """The event's deepest node: execution, proposal, session, alert, then remote session."""
        ids = self.ids.get(e.seq) or ids_of(e)
        if "execution_id" in ids:
            return "execution", ids["execution_id"]
        if ids.get("tool_call_id") in self.proposals:
            return "proposal", ids["tool_call_id"]
        if "agent_session_id" in ids:
            return "agent_session", ids["agent_session_id"]
        if "alert_id" in ids:
            return "alert", ids["alert_id"]
        if "remote_session" in ids:
            return "remote_session", ids["remote_session"]
        return None

    def _link(self, e: AuditEvent, key: _Key) -> None:
        ids = self.ids[e.seq]
        kind = key[0]
        parent: _Key | None = None
        if kind == "execution":
            if ids.get("tool_call_id") in self.proposals:
                parent = "proposal", ids["tool_call_id"]
            elif "agent_session_id" in ids:
                parent = "agent_session", ids["agent_session_id"]
        elif kind == "proposal" and "agent_session_id" in ids:
            parent = "agent_session", ids["agent_session_id"]
        elif kind == "agent_session" and e.actor_type == "human" and e.target_type == "agent_session":
            # Events come in time order: the first alert a person sent holds the session, later ones stay lines.
            if "alert_id" in ids and key not in self.parents:
                parent = "alert", ids["alert_id"]
        if parent is not None and key not in self.parents:
            self.parents[key] = parent

    def root_of(self, key: _Key) -> _Key:
        # Each parent is of a higher kind than its child: the walk ends.
        while (parent := self.parents.get(key)) is not None:
            key = parent
        return key

    def node(self, key: _Key, kept: set[int]) -> ChainNode | None:
        """The node with its kept lines and its children, in time order; None when nothing of it was kept."""
        kind, node_id = key
        lines = [e for e in self.lines.get(key, []) if e.seq in kept]
        nodes = [n for n in (self.node(child, kept) for child in self.children.get(key, [])) if n is not None]
        if not lines and not nodes:
            return None
        items: list[ChainNode | AuditEvent] = [*lines, *nodes]
        items.sort(key=_first_of)
        own = self.lines.get(key, [])
        return ChainNode(kind, node_id, self._title(key, own), self._status(key, own), _strictest(own), items)

    def _title(self, key: _Key, own: list[AuditEvent]) -> str:
        kind, node_id = key
        title: str | None = None
        if kind == "alert":
            title = next((e.target_name for e in own if e.action == "alert.fired"), None)
        elif kind == "agent_session":
            title = next((e.target_name for e in own if e.action == "agent_session.started"), None)
        elif kind == "proposal":
            step = next((_first_step(e) for e in own if e.action == "approval.requested"), {})
            title = step.get("command") or step.get("path")
        elif kind == "execution":
            started = next((e for e in own if e.action == "execution.started"), None)
            title = (started.result_detail or {}).get("command") if started is not None else None
        return title or f"{kind} {node_id[:8]}"

    def _status(self, key: _Key, own: list[AuditEvent]) -> str | None:
        kind, node_id = key
        if kind == "alert":
            states = [_ALERT_STATES[e.action] for e in own if e.action in _ALERT_STATES]
            return states[-1] if states else None
        if kind == "agent_session":
            return "ended" if any(e.action == "agent_session.ended" for e in own) else "open"
        if kind == "proposal":
            return outcome_of(self.calls[node_id])
        if kind == "execution":
            if any(e.action == "execution.refused" for e in own):
                return "refused"
            return next((e.result for e in reversed(own) if e.action == "execution.finished"), None)
        return None


def _first_of(item: "ChainNode | AuditEvent") -> tuple[datetime, int]:
    while isinstance(item, ChainNode):
        item = item.items[0]
    return item.time, item.seq


def _lines(node: ChainNode) -> list[AuditEvent]:
    found: list[AuditEvent] = []
    for item in node.items:
        found.extend(_lines(item) if isinstance(item, ChainNode) else [item])
    return found


def build_chain(events: list[AuditEvent], start: AuditEvent, cap: int = CHAIN_CAP) -> Chain:
    """The tree of `start`'s top ancestor. Over `cap` events, the earliest `cap` are drawn and the chain says it was
    cut; the nodes, their parents, titles and statuses still come from every event given."""
    ordered = _ordered(events)
    truncated = len(ordered) > cap
    kept = {e.seq for e in ordered[:cap]}
    folding = _Folding(ordered)
    key = folding.node_of(start)
    root = None if key is None else folding.node(folding.root_of(key), kept)
    if root is None:
        return Chain(None, 0, None, None, truncated)
    drawn = _lines(root)
    return Chain(root, len(drawn), min(e.time for e in drawn), max(e.time for e in drawn), truncated)


def fold_story(events: list[AuditEvent], after: list[AuditEvent]) -> dict[str, Any]:
    """A proposal's story from the events of its tool call (one of them its approval.requested), and `next`, the
    agent's first event in `after`, the events of its session after the proposal ended."""
    ordered = _ordered(events)
    requested = next((e for e in ordered if e.action == "approval.requested"), None)
    if requested is None:
        raise ValueError("a story needs its approval.requested event")
    detail = requested.result_detail or {}
    steps = detail.get("steps") or []
    servers: list[str] = []
    for step in steps:
        for name in [*(step.get("servers") or ()), *(step.get("allowlisted") or ())]:
            if name not in servers:
                servers.append(name)
    first = _first_step(requested)
    decisions = [e for e in ordered if e.action in _DECISIONS]
    decided_by: list[str] = []
    for e in decisions:
        if e.actor_name not in decided_by:
            decided_by.append(e.actor_name)
    actor = requested.actor_details or {}
    person = None
    if requested.on_behalf_of_id is not None:
        person = {"id": requested.on_behalf_of_id, "name": requested.on_behalf_of_name}
    return {
        "id": (requested.context or {}).get("tool_call_id"),
        "requested_at": requested.time,
        "profile": actor.get("profile"),
        "model": actor.get("model") or None,
        "person": person,
        "servers": servers,
        "first": first.get("command") or first.get("path"),
        "steps": len(steps),
        "risk_class": requested.risk_class,
        "outcome": outcome_of(ordered),
        "decided_by": decided_by,
        "seconds_to_decision": int((decisions[-1].time - requested.time).total_seconds()) if decisions else None,
        "reason": detail.get("reason"),
        "expected_effect": detail.get("expected_effect"),
        "undo": detail.get("undo"),
        "events": ordered,
        "next": next((e for e in _ordered(after) if e.actor_type == "agent"), None),
    }
