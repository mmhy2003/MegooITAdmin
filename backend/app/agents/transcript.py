"""The transcript's turn rules: whether a person's message is still owed its turn, whether that turn started or a stop
was asked for, the session's totals, and the worker's scan for owed turns, which applies the same rule in SQL.

Rows are `(seq, role, content)`, as `agent_messages` holds them."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.orm import aliased

from app.agents.models import TURN_END_EVENTS, AgentMessage, AgentSession


@dataclass(frozen=True)
class TurnState:
    owed: bool  # a person's message has no turn end after it
    started: bool  # owed, and an assistant or tool row follows that message
    stop_requested: bool  # owed, and a stop_requested note follows that message
    last_user_seq: int | None


def is_turn_end(role: str, content: Any) -> bool:
    """An agent's reply with no tool call, or a note whose event ends a turn."""
    if role == "assistant":
        return not content.get("tool_calls")
    return role == "system" and content.get("event") in TURN_END_EVENTS


def turn_state(rows: Sequence[tuple[int, str, Any]]) -> TurnState:
    owed = started = stop_requested = False
    last_user_seq = None
    for seq, role, content in sorted(rows, key=lambda row: row[0]):
        if role == "user":
            owed, started, stop_requested, last_user_seq = True, False, False, seq
        elif not owed:
            continue
        elif is_turn_end(role, content):
            owed = started = stop_requested = False
        elif role in ("assistant", "tool"):
            started = True
        elif role == "system" and content.get("event") == "stop_requested":
            stop_requested = True
    return TurnState(owed, started, stop_requested, last_user_seq)


def totals(rows: Iterable[Any]) -> tuple[int, int, int | None]:
    """The input and output tokens of rows with `input_tokens`, `output_tokens` and `cost_microusd`, and their cost:
    None when no row has one."""
    input_tokens = output_tokens = 0
    cost = None
    for row in rows:
        input_tokens += row.input_tokens or 0
        output_tokens += row.output_tokens or 0
        if row.cost_microusd is not None:
            cost = (cost or 0) + row.cost_microusd
    return input_tokens, output_tokens, cost


def owed_condition(session_id: ColumnElement) -> ColumnElement[bool]:
    """Whether the session of `session_id`, a column of the outer query, is owed its turn: a person's message with no
    turn end after it."""
    asked = aliased(AgentMessage)
    later = aliased(AgentMessage)
    turn_end = or_(
        and_(later.role == "assistant", func.coalesce(func.jsonb_array_length(later.content["tool_calls"]), 0) == 0),
        and_(later.role == "system", later.content["event"].astext.in_(sorted(TURN_END_EVENTS))),
    )
    ended_after = exists().where(later.session_id == asked.session_id, later.seq > asked.seq, turn_end)
    return exists().where(asked.session_id == session_id, asked.role == "user", ~ended_after)


def owed_sessions_query() -> Select:
    """The IDs of the open sessions whose turn is owed, the oldest session first."""
    query = select(AgentSession.id).where(AgentSession.ended_at.is_(None), owed_condition(AgentSession.id))
    return query.order_by(AgentSession.started_at)
