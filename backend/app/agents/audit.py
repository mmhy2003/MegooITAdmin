"""The worker's audit events: each by the agent of the session, on behalf of its person, on the session. They hold
counts, outcomes and reasons, never a message's text."""

from typing import TYPE_CHECKING
from uuid import UUID

from app.agents import actions
from app.agents.driver import AgentSaid, SandboxEnded
from app.audit import Actor, Event, Person, Result, Target

if TYPE_CHECKING:
    from app.agents.worker.store import SessionNow


def _event(s: "SessionNow", action: str, detail: dict, result: Result = Result.SUCCESS) -> Event:
    return Event(
        action=action,
        actor=Actor.agent(s.id, s.profile_name, s.model or ""),
        on_behalf_of=Person(id=str(s.user_id), name=s.person_name),
        target=Target(type="agent_session", id=str(s.id), name=s.title),
        context={"agent_session_id": str(s.id)},
        result=result,
        result_detail=detail,
    )


def message_sent(s: "SessionNow", seq: int, said: AgentSaid) -> Event:
    detail = {
        "seq": seq,
        "input_tokens": said.input_tokens,
        "output_tokens": said.output_tokens,
        "cost_microusd": said.cost_microusd,
        "tool_calls": len(said.tool_calls),
    }
    return _event(s, actions.AGENT_MESSAGE_SENT, detail)


def turn_ended(s: "SessionNow", event: str, reason: str | None) -> Event:
    """A turn ended by a note: FAILURE when it failed."""
    result = Result.FAILURE if event == "turn_failed" else Result.SUCCESS
    return _event(s, actions.AGENT_SESSION_TURN_ENDED, {"outcome": event, "reason": reason}, result)


def session_ended(s: "SessionNow", reason: str | None, totals: tuple[int, int, int | None]) -> Event:
    input_tokens, output_tokens, cost = totals
    detail = {"reason": reason, "input_tokens": input_tokens, "output_tokens": output_tokens, "cost_microusd": cost}
    return _event(s, actions.AGENT_SESSION_ENDED, detail)


def sandbox_started(s: "SessionNow", agent: str) -> Event:
    return _event(s, actions.AGENT_SESSION_SANDBOX_STARTED, {"agent": agent})


def sandbox_ended(s: "SessionNow", ended: SandboxEnded) -> Event:
    detail = {"agent": ended.agent, "exit_code": ended.exit_code, "reason": ended.reason}
    return _event(s, actions.AGENT_SESSION_SANDBOX_ENDED, detail)


def write_up_ended(
    s: "SessionNow",
    state: str,
    reason: str | None,
    attempt: int,
    entry_id: UUID | None,
    entry_version: int | None,
    input_tokens: int,
    output_tokens: int,
) -> Event:
    """A write-up's end, a skipped one's too: FAILURE when it failed."""
    detail = {
        "state": state,
        "reason": reason,
        "attempt": attempt,
        "entry_id": None if entry_id is None else str(entry_id),
        "entry_version": entry_version,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }
    result = Result.FAILURE if state == "failed" else Result.SUCCESS
    return _event(s, actions.AGENT_SESSION_WRITE_UP_ENDED, detail, result)
