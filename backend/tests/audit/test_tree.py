"""The chain's tree and a proposal's story, folded from events built in memory: no database."""

from datetime import UTC, datetime, timedelta
from typing import Any

from app.audit import Actor, AuditEvent, Event, Person, Result, Target
from app.audit.tree import ChainNode, build_chain, fold_story, ids_of, outcome_of

ALERT = "a1a1a1a1-0000-4000-8000-000000000001"
ALERT_2 = "a2a2a2a2-0000-4000-8000-000000000002"
SESSION = "5e5e5e5e-0000-4000-8000-000000000003"
T1 = "71717171-0000-4000-8000-000000000004"
T2 = "72727272-0000-4000-8000-000000000005"
T3 = "73737373-0000-4000-8000-000000000006"
E1 = "e1e1e1e1-0000-4000-8000-000000000007"
SERVER = "5f5f5f5f-0000-4000-8000-000000000008"
GROUP = "96969696-0000-4000-8000-000000000009"
BOB = Actor.human(7, "Bob")
CAROL = Actor.human(8, "Carol")
AGENT = Actor.agent(SESSION, "Ops", "gpt-x")
FOR_BOB = Person(id="7", name="Bob")
START = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)


class _Night:
    """Builds the events of one night in order, one minute apart, numbered from 1. `fields` keeps what each was
    built from, so the night can also be recorded for real."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []
        self.fields: list[dict[str, Any]] = []

    def add(self, action: str, actor: Actor = AGENT, **fields: Any) -> AuditEvent:
        if actor.type.value == "agent":
            fields.setdefault("on_behalf_of", FOR_BOB)
        self.fields.append({"action": action, "actor": actor, **fields})
        columns = Event(action=action, actor=actor, **fields).columns()
        seq = len(self.events) + 1
        row = AuditEvent(seq=seq, time=START + timedelta(minutes=seq), prev_hash=b"", hash=b"", **columns)
        self.events.append(row)
        return row


def _call(tool_call_id: str, **more: str) -> dict[str, str]:
    return {"agent_session_id": SESSION, "tool_call_id": tool_call_id, "server_group_id": GROUP, **more}


def _proposal(tool_call_id: str) -> Target:
    return Target(type="proposal", id=tool_call_id)


def incident(*, session_started: bool = True, second_alert: bool = False) -> _Night:
    """The staged night on web-01: an alert, a person sends it to the assistant, which proposes T1 (approved after an
    edit, runs as E1) and T2 (rejected), and reads with T3 without asking anyone."""
    night = _Night()
    web_01 = Target(type="server", id=SERVER, name="web-01")
    session = Target(type="agent_session", id=SESSION, name="Disk full on web-01")
    night.add(
        "alert.fired",
        Actor.system("collector"),
        target=Target(type="alert", id=ALERT, name="Disk almost full"),
        context={"server_id": SERVER, "server_group_id": GROUP},
    )
    if session_started:
        night.add("agent_session.started", BOB, target=session, context={"alert_id": ALERT})
    night.add("agent_message.sent", target=session, context={"agent_session_id": SESSION})
    steps = [
        {"step": 1, "kind": "command", "command": "du -sh /var/log", "servers": ["web-01"], "risk_class": "change"},
        {"step": 2, "kind": "command", "command": "journalctl --vacuum-size=200M", "servers": ["web-01"]},
    ]
    detail = {"tool": "run_command", "steps": steps, "reason": "Disk at 97%", "expected_effect": "Frees 2 GB",
              "undo": "None needed"}
    night.add("approval.requested", target=web_01, context=_call(T1), result_detail=detail, risk_class="change")
    night.add("approval.viewed", BOB, target=_proposal(T1), context=_call(T1), risk_class="change")
    night.add("approval.edited", BOB, target=_proposal(T1), context=_call(T1), risk_class="change")
    night.add("approval.granted", BOB, target=_proposal(T1), context=_call(T1), risk_class="change")
    executions = [{"step": 1, "server_id": SERVER, "execution_id": E1, "exit_status": 0}]
    night.add(
        "tool_call.run",
        target=web_01,
        context=_call(T1),
        result_detail={"tool": "run_command", "executions": executions, "failed_at": None},
        risk_class="change",
    )
    night.add(
        "execution.started",
        Actor.system("executor"),
        on_behalf_of=FOR_BOB,
        target=web_01,
        context=_call(T1, execution_id=E1),
        result_detail={"command": "du -sh /var/log", "tool": "run_command"},
    )
    night.add(
        "execution.finished",
        Actor.system("executor"),
        on_behalf_of=FOR_BOB,
        target=web_01,
        context=_call(T1, execution_id=E1),
        result_detail={"exit_status": 0},
    )
    rm = {"tool": "run_command", "steps": [{"step": 1, "kind": "command", "command": "rm -rf /var/log/old"}]}
    night.add("approval.requested", target=web_01, context=_call(T2), result_detail=rm, risk_class="destructive")
    night.add("approval.rejected", CAROL, target=_proposal(T2), context=_call(T2), reason="Too broad")
    night.add("tool_call.rejected", target=web_01, context=_call(T2), result=Result.FAILURE, risk_class="destructive")
    night.add(
        "tool_call.run",
        target=web_01,
        context=_call(T3),
        result_detail={"tool": "read_file", "failed_at": None},
        risk_class="server_read",
    )
    if second_alert:
        night.add("agent_message.sent", BOB, target=session, context={"alert_id": ALERT_2})
    night.add(
        "alert.resolved",
        Actor.system("collector"),
        target=Target(type="alert", id=ALERT, name="Disk almost full"),
        context={"server_id": SERVER, "server_group_id": GROUP},
    )
    return night


def _first(events: list[AuditEvent], action: str, tool_call_id: str | None = None) -> AuditEvent:
    return next(
        e
        for e in events
        if e.action == action and (tool_call_id is None or e.context.get("tool_call_id") == tool_call_id)
    )


def _shape(node: ChainNode) -> tuple:
    """A node as (kind, id, title, status, [its items]), an event as its action."""
    items = [_shape(item) if isinstance(item, ChainNode) else item.action for item in node.items]
    return node.kind, node.id, node.title, node.status, items


def test_ids_of_reads_the_alert_and_the_session_from_the_target_or_the_context() -> None:
    events = incident().events
    assert ids_of(events[0]) == {"alert_id": ALERT}
    assert ids_of(events[1]) == {"alert_id": ALERT, "agent_session_id": SESSION}
    executed = _first(events, "execution.started")
    assert ids_of(executed) == {"agent_session_id": SESSION, "tool_call_id": T1, "execution_id": E1}
    remote = AuditEvent(action="remote_session.started", target_type=None, context={"remote_session": "r1"})
    assert ids_of(remote) == {"remote_session": "r1"}


def test_the_night_folds_into_alert_session_proposals_and_execution() -> None:
    events = incident().events
    chain = build_chain(events, events[0])

    assert chain.root is not None
    assert _shape(chain.root) == (
        "alert",
        ALERT,
        "Disk almost full",
        "resolved",
        [
            "alert.fired",
            (
                "agent_session",
                SESSION,
                "Disk full on web-01",
                "open",
                [
                    "agent_session.started",
                    "agent_message.sent",
                    (
                        "proposal",
                        T1,
                        "du -sh /var/log",
                        "ran",
                        [
                            "approval.requested",
                            "approval.viewed",
                            "approval.edited",
                            "approval.granted",
                            "tool_call.run",
                            ("execution", E1, "du -sh /var/log", "success",
                             ["execution.started", "execution.finished"]),
                        ],
                    ),
                    (
                        "proposal",
                        T2,
                        "rm -rf /var/log/old",
                        "rejected",
                        ["approval.requested", "approval.rejected", "tool_call.rejected"],
                    ),
                    "tool_call.run",
                ],
            ),
            "alert.resolved",
        ],
    )
    assert chain.count == len(events)
    assert (chain.first_time, chain.last_time) == (events[0].time, events[-1].time)
    assert not chain.truncated
    t2 = chain.root.items[1].items[3]
    assert (t2.risk_class, chain.root.items[1].items[2].risk_class) == ("destructive", "change")


def test_the_chain_of_an_execution_has_the_same_root() -> None:
    events = incident().events
    from_alert = build_chain(events, events[0])
    from_execution = build_chain(events, _first(events, "execution.finished"))
    assert from_execution == from_alert


def test_a_hidden_session_start_falls_back_to_kind_and_short_id_and_the_session_is_the_root() -> None:
    events = [e for e in incident(session_started=False).events if not e.action.startswith("alert.")]
    chain = build_chain(events, _first(events, "execution.finished"))
    assert chain.root is not None
    assert (chain.root.kind, chain.root.title) == ("agent_session", "agent_session 5e5e5e5e")


def test_a_node_without_its_titled_event_falls_back_to_kind_and_short_id() -> None:
    events = [e for e in incident().events if e.action not in {"alert.fired", "execution.started"}]
    chain = build_chain(events, events[0])
    assert chain.root is not None
    execution = chain.root.items[0].items[2].items[-1]
    assert (chain.root.title, execution.title) == ("alert a1a1a1a1", "execution e1e1e1e1")


def test_an_expiry_without_a_session_lands_in_its_proposal() -> None:
    night = incident()
    events = [e for e in night.events if e.context.get("tool_call_id") != T2]
    expired = night.add(
        "approval.expired", Actor.system("approvals"), target=_proposal(T2), context={"tool_call_id": T2}
    )
    t2 = [e for e in night.events if e.context.get("tool_call_id") == T2 and e.action == "approval.requested"]
    events = sorted([*events, *t2, expired], key=lambda e: e.seq)
    chain = build_chain(events, expired)
    assert chain.root is not None and chain.root.kind == "alert"
    proposal = chain.root.items[1].items[3]
    assert _shape(proposal) == ("proposal", T2, "rm -rf /var/log/old", "expired",
                                ["approval.requested", "approval.expired"])
    assert outcome_of([*t2, expired]) == "expired"


def test_a_later_alert_sent_to_the_session_stays_one_of_its_lines() -> None:
    events = incident(second_alert=True).events
    chain = build_chain(events, events[0])
    assert chain.root is not None and chain.root.id == ALERT
    session = chain.root.items[1]
    assert session.items[-1].action == "agent_message.sent"
    assert chain.count == len(events)


def test_over_the_cap_the_earliest_events_are_kept() -> None:
    events = incident().events
    chain = build_chain(list(reversed(events)), events[0], cap=5)
    assert chain.truncated
    assert chain.count == 5
    assert chain.last_time == events[4].time


def test_an_event_without_ids_has_no_chain() -> None:
    lone = AuditEvent(seq=1, time=START, action="server.changed", target_type="server", target_id=SERVER, context={})
    chain = build_chain([lone], lone)
    assert (chain.root, chain.count, chain.first_time, chain.last_time) == (None, 0, None, None)


def test_outcomes() -> None:
    def run(failed_at: Any) -> AuditEvent:
        return AuditEvent(action="tool_call.run", result_detail={"failed_at": failed_at})

    assert outcome_of([run(None)]) == "ran"
    assert outcome_of([run({"step": 1, "server": "web-01"})]) == "failed"
    assert outcome_of([AuditEvent(action="tool_call.failed", result_detail=None)]) == "failed"
    assert outcome_of([AuditEvent(action="tool_call.rejected", result_detail=None)]) == "rejected"
    assert outcome_of([AuditEvent(action="approval.requested", result_detail={})]) == "waiting"


def test_the_story_of_a_proposal() -> None:
    night = incident()
    events = [e for e in night.events if e.context.get("tool_call_id") == T1]
    ran = _first(events, "tool_call.run")
    after = [e for e in night.events if e.time > ran.time and e.context.get("tool_call_id") != T1]

    story = fold_story(events, after)

    requested, granted = _first(events, "approval.requested"), _first(events, "approval.granted")
    assert story["id"] == T1
    assert story["requested_at"] == requested.time
    assert (story["profile"], story["model"]) == ("Ops", "gpt-x")
    assert story["person"] == {"id": "7", "name": "Bob"}
    assert story["servers"] == ["web-01"]
    assert (story["first"], story["steps"], story["risk_class"]) == ("du -sh /var/log", 2, "change")
    assert story["outcome"] == "ran"
    assert story["decided_by"] == ["Bob"]
    assert story["seconds_to_decision"] == int((granted.time - requested.time).total_seconds())
    assert (story["reason"], story["expected_effect"], story["undo"]) == ("Disk at 97%", "Frees 2 GB", "None needed")
    assert [e.seq for e in story["events"]] == [e.seq for e in events]
    assert story["next"] is _first(night.events, "approval.requested", T2)


def test_a_story_without_a_decision_or_a_next_event() -> None:
    events = [e for e in incident().events if e.context.get("tool_call_id") == T1][:2]
    story = fold_story(events, [])
    assert (story["outcome"], story["decided_by"], story["seconds_to_decision"], story["next"]) == (
        "waiting",
        [],
        None,
        None,
    )
